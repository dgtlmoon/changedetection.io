"""
Pure Python metadata extractor - no lxml, no memory leaks.

This module provides a fast, memory-efficient alternative to extruct for common
e-commerce metadata extraction. It handles:
- JSON-LD (covers 80%+ of modern sites)
- OpenGraph meta tags
- Basic microdata attributes

Uses Python's built-in html.parser instead of lxml/libxml2, avoiding C-level
memory allocation issues. For edge cases, the main processor can fall back to
extruct (with subprocess isolation on Linux).
"""

from html.parser import HTMLParser
import json
import re
from loguru import logger
from . import Restock


class JSONLDExtractor(HTMLParser):
    """
    Extract JSON-LD structured data from HTML.

    Finds all <script type="application/ld+json"> tags and parses their content.
    Handles multiple JSON-LD blocks on the same page.
    """

    def __init__(self):
        super().__init__()
        self.in_jsonld = False
        self.data = []  # List of all parsed JSON-LD objects
        self.current_script = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script':
            # Check if this is a JSON-LD script tag
            for attr, value in attrs:
                if attr == 'type' and value == 'application/ld+json':
                    self.in_jsonld = True
                    self.current_script = []
                    break

    def handle_data(self, data):
        if self.in_jsonld:
            self.current_script.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.in_jsonld:
            # Parse the accumulated script content
            script_content = ''.join(self.current_script)
            if script_content.strip():
                try:
                    # Parse JSON (handles both objects and arrays)
                    parsed = json.loads(script_content)
                    if isinstance(parsed, list):
                        self.data.extend(parsed)
                    else:
                        self.data.append(parsed)
                except json.JSONDecodeError as e:
                    logger.debug(f"Failed to parse JSON-LD: {e}")
                    pass

            self.in_jsonld = False
            self.current_script = []


class OpenGraphExtractor(HTMLParser):
    """
    Extract OpenGraph meta tags from HTML.

    Finds <meta property="og:*"> tags commonly used for social media sharing.
    """

    def __init__(self):
        super().__init__()
        self.og_data = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'meta':
            attrs_dict = dict(attrs)
            prop = attrs_dict.get('property', '')

            # Extract OpenGraph properties
            if prop.startswith('og:'):
                content = attrs_dict.get('content', '')
                if content:
                    self.og_data[prop] = content


_GTIN_PRIORITY = ('gtin', 'gtin14', 'gtin13', 'gtin12', 'gtin8')


def _clean_identifier(value):
    """Normalise a structured-data product identifier (SKU / MPN / GTIN / productID) to a trimmed string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, list):
        for item in value:
            cleaned = _clean_identifier(item)
            if cleaned:
                return cleaned
        return None
    if isinstance(value, (str, int)):
        text = str(value).strip()
        return text or None
    return None


def _identifier_key_rank(key):
    """Return (tier, sub_rank) for a schema.org product identifier property name, or None.

    Preference order matches schema.org Product conventions (#4764):
    sku -> mpn -> gtin* -> productID.
    """
    if not isinstance(key, str):
        return None
    lower = key.strip().lower()
    if lower == 'sku':
        return (0, 0)
    if lower == 'mpn':
        return (1, 0)
    if lower.startswith('gtin'):
        sub = _GTIN_PRIORITY.index(lower) if lower in _GTIN_PRIORITY else len(_GTIN_PRIORITY)
        return (2, sub)
    if lower == 'productid':
        return (3, 0)
    return None


def _is_product_type(type_value) -> bool:
    """True when a JSON-LD @type or microdata type represents schema.org Product."""
    if not type_value:
        return False
    types = type_value if isinstance(type_value, list) else [type_value]
    for entry in types:
        if not isinstance(entry, str):
            continue
        cleaned = re.sub(r'^https?://schema\.org/', '', entry.strip(), flags=re.IGNORECASE).lower()
        if cleaned == 'product':
            return True
    return False


def _iter_jsonld_dicts(obj):
    """Yield every dict node inside a parsed JSON-LD document (including @graph and nested lists)."""
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            if isinstance(value, (dict, list)):
                yield from _iter_jsonld_dicts(value)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                yield from _iter_jsonld_dicts(item)


def _collect_identifiers_from_mapping(mapping, source_rank, best):
    """Update best = (rank_tuple, value) from a dict of schema.org properties."""
    if not isinstance(mapping, dict):
        return best
    for key, raw_val in mapping.items():
        key_rank = _identifier_key_rank(key)
        if key_rank is None:
            continue
        cleaned = _clean_identifier(raw_val)
        if not cleaned:
            continue
        candidate_rank = (key_rank[0], source_rank, key_rank[1])
        if best is None or candidate_rank < best[0]:
            best = (candidate_rank, cleaned)
    return best


def _extract_from_offers(offers, source_rank, best):
    """Scan nested Offer dict(s) inside a Product's `offers` property for identifiers."""
    if isinstance(offers, dict):
        props = offers.get('properties') if isinstance(offers.get('properties'), dict) else offers
        best = _collect_identifiers_from_mapping(props, source_rank, best)
    elif isinstance(offers, list):
        for offer in offers:
            if isinstance(offer, dict):
                props = offer.get('properties') if isinstance(offer.get('properties'), dict) else offer
                best = _collect_identifiers_from_mapping(props, source_rank, best)
    return best


def extract_product_sku_from_jsonld(jsonld_blocks):
    """Extract the best product identifier (sku > mpn > gtin* > productID) from JSON-LD blocks."""
    if not jsonld_blocks:
        return None

    best_product = None
    best_fallback = None

    for block in jsonld_blocks:
        for node in _iter_jsonld_dicts(block):
            if _is_product_type(node.get('@type')):
                best_product = _collect_identifiers_from_mapping(node, source_rank=0, best=best_product)
                for offer_key in ('offers', 'Offers'):
                    if offer_key in node:
                        best_product = _extract_from_offers(node[offer_key], source_rank=1, best=best_product)
            else:
                best_fallback = _collect_identifiers_from_mapping(node, source_rank=2, best=best_fallback)

    winner = best_product if best_product is not None else best_fallback
    return winner[1] if winner is not None else None


def extract_product_sku_from_microdata_list(microdata_items):
    """Extract the best product identifier (sku > mpn > gtin* > productID) from extruct microdata items."""
    if not microdata_items:
        return None

    best_product = None
    best_fallback = None

    def _walk(item):
        nonlocal best_product, best_fallback
        if isinstance(item, list):
            for entry in item:
                _walk(entry)
            return
        if not isinstance(item, dict):
            return
        props = item.get('properties')
        if isinstance(props, dict):
            if _is_product_type(item.get('type')):
                best_product = _collect_identifiers_from_mapping(props, source_rank=0, best=best_product)
                if 'offers' in props:
                    best_product = _extract_from_offers(props['offers'], source_rank=1, best=best_product)
            else:
                best_fallback = _collect_identifiers_from_mapping(props, source_rank=2, best=best_fallback)
            for value in props.values():
                if isinstance(value, (dict, list)):
                    _walk(value)

    _walk(microdata_items)
    winner = best_product if best_product is not None else best_fallback
    return winner[1] if winner is not None else None


class MicrodataExtractor(HTMLParser):
    """
    Extract basic microdata attributes from HTML.

    Finds elements with itemprop attributes. This is a simplified extractor
    that doesn't handle nested itemscope/itemtype hierarchies - for complex
    cases, use extruct as fallback.
    """

    def __init__(self):
        super().__init__()
        self.microdata = {}
        self.microdata_identifiers = {}
        self.current_itemprop = None
        self._current_identifier_prop = None
        self._current_identifier_text = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)

        if 'itemprop' in attrs_dict:
            itemprop = attrs_dict['itemprop']

            # Price/currency/availability can be in content/href attributes
            if itemprop == 'price':
                if 'content' in attrs_dict:
                    self.microdata['price'] = attrs_dict['content']
                else:
                    self.current_itemprop = 'price'

            elif itemprop == 'priceCurrency':
                if 'content' in attrs_dict:
                    self.microdata['currency'] = attrs_dict['content']
                else:
                    self.current_itemprop = 'priceCurrency'

            elif itemprop == 'availability':
                # Can be in href (link) or content (meta)
                if 'href' in attrs_dict:
                    self.microdata['availability'] = attrs_dict['href']
                elif 'content' in attrs_dict:
                    self.microdata['availability'] = attrs_dict['content']
                else:
                    self.current_itemprop = 'availability'

            elif _identifier_key_rank(itemprop) is not None:
                prop_lower = itemprop.strip().lower()
                if 'content' in attrs_dict:
                    cleaned = _clean_identifier(attrs_dict['content'])
                    if cleaned and prop_lower not in self.microdata_identifiers:
                        self.microdata_identifiers[prop_lower] = cleaned
                else:
                    self._current_identifier_prop = prop_lower
                    self._current_identifier_text = []

    def handle_data(self, data):
        # Capture text content for itemprop elements
        if self.current_itemprop == 'price':
            # Try to extract numeric price from text
            try:
                # Not [^\d.] + float(), that breaks "39,99" (#4493), see Restock.parse_currency() for every caller
                price = Restock().parse_currency(data.strip())
                if price is not None:
                    self.microdata['price'] = price
            except ValueError:
                pass
        elif self.current_itemprop == 'priceCurrency':
            currency = data.strip()
            if currency:
                self.microdata['currency'] = currency
        elif self.current_itemprop == 'availability':
            availability = data.strip()
            if availability:
                self.microdata['availability'] = availability
        elif self._current_identifier_prop:
            self._current_identifier_text.append(data)

    def handle_endtag(self, tag):
        if self._current_identifier_prop:
            cleaned = _clean_identifier(''.join(self._current_identifier_text))
            if cleaned and self._current_identifier_prop not in self.microdata_identifiers:
                self.microdata_identifiers[self._current_identifier_prop] = cleaned
            self._current_identifier_prop = None
            self._current_identifier_text = []
        # Reset current itemprop after closing tag
        self.current_itemprop = None


def extract_metadata_pure_python(html_content):
    """
    Extract structured metadata from HTML using pure Python parsers.

    Returns a dict with three keys:
    - 'json-ld': List of parsed JSON-LD objects
    - 'opengraph': Dict of OpenGraph properties
    - 'microdata': Dict of microdata properties

    Args:
        html_content: HTML string to parse

    Returns:
        dict: Extracted metadata in three formats
    """
    result = {
        'json-ld': [],
        'opengraph': {},
        'microdata': {}
    }

    # Extract JSON-LD
    try:
        jsonld_extractor = JSONLDExtractor()
        jsonld_extractor.feed(html_content)
        result['json-ld'] = jsonld_extractor.data
        logger.trace(f"Pure Python: Found {len(jsonld_extractor.data)} JSON-LD blocks")
    except Exception as e:
        logger.debug(f"JSON-LD extraction failed: {e}")

    # Extract OpenGraph
    try:
        og_extractor = OpenGraphExtractor()
        og_extractor.feed(html_content)
        result['opengraph'] = og_extractor.og_data
        if result['opengraph']:
            logger.trace(f"Pure Python: Found {len(og_extractor.og_data)} OpenGraph tags")
    except Exception as e:
        logger.debug(f"OpenGraph extraction failed: {e}")

    # Extract Microdata
    try:
        microdata_extractor = MicrodataExtractor()
        microdata_extractor.feed(html_content)
        best_microdata_id = _collect_identifiers_from_mapping(microdata_extractor.microdata_identifiers, source_rank=0, best=None)
        if best_microdata_id is not None:
            microdata_extractor.microdata['sku'] = best_microdata_id[1]
        result['microdata'] = microdata_extractor.microdata
        if result['microdata']:
            logger.trace(f"Pure Python: Found microdata: {result['microdata']}")
    except Exception as e:
        logger.debug(f"Microdata extraction failed: {e}")

    return result


def query_price_availability(extracted_data):
    """
    Query extracted metadata for price and availability information.

    Uses jsonpath_ng to query JSON-LD data (same approach as extruct).
    Falls back to OpenGraph and microdata if JSON-LD doesn't have the data.

    Args:
        extracted_data: Dict from extract_metadata_pure_python()

    Returns:
        dict: {'price': float, 'currency': str, 'availability': str}
    """
    from jsonpath_ng import parse

    result = {}

    # 1. Try JSON-LD first (most reliable and common)
    for data in extracted_data.get('json-ld', []):
        try:
            # Use jsonpath to find price/availability anywhere in the structure
            price_parse = parse('$..(price|Price)')
            availability_parse = parse('$..(availability|Availability)')
            currency_parse = parse('$..(priceCurrency|currency|priceCurrency)')

            price_results = [m.value for m in price_parse.find(data)]
            if price_results and not result.get('price'):
                # Handle various price formats
                price_val = price_results[0]
                if isinstance(price_val, (int, float)):
                    result['price'] = float(price_val)
                elif isinstance(price_val, str):
                    # Extract numeric value from string, see Restock.parse_currency() for every caller
                    try:
                        result['price'] = Restock().parse_currency(price_val)
                    except ValueError:
                        pass

            avail_results = [m.value for m in availability_parse.find(data)]
            if avail_results and not result.get('availability'):
                result['availability'] = str(avail_results[0])

            curr_results = [m.value for m in currency_parse.find(data)]
            if curr_results and not result.get('currency'):
                result['currency'] = str(curr_results[0])

            # If we found price, this JSON-LD block is good
            if result.get('price'):
                logger.debug(f"Pure Python: Found price data in JSON-LD: {result}")
                break

        except Exception as e:
            logger.debug(f"Error querying JSON-LD: {e}")
            continue

    # 2. Try OpenGraph if JSON-LD didn't provide everything
    og_data = extracted_data.get('opengraph', {})
    if not result.get('price') and 'og:price:amount' in og_data:
        try:
            result['price'] = float(og_data['og:price:amount'])
        except ValueError:
            pass
    if not result.get('currency') and 'og:price:currency' in og_data:
        result['currency'] = og_data['og:price:currency']
    if not result.get('availability') and 'og:availability' in og_data:
        result['availability'] = og_data['og:availability']

    # 3. Use microdata as last resort
    microdata = extracted_data.get('microdata', {})
    if not result.get('price') and 'price' in microdata:
        result['price'] = microdata['price']
    if not result.get('currency') and 'currency' in microdata:
        result['currency'] = microdata['currency']
    if not result.get('availability') and 'availability' in microdata:
        result['availability'] = microdata['availability']

    # Extract product identifier (sku > mpn > gtin* > productID) from JSON-LD first, then microdata.
    sku = extract_product_sku_from_jsonld(extracted_data.get('json-ld', []))
    if not sku and microdata.get('sku'):
        sku = microdata['sku']
    if sku:
        result['sku'] = sku

    # result['price'] could be float or str here, depending on the website, for example it might contain "1,00" commas, etc.
    # using something like babel you need to know the locale of the website and even then it can be problematic
    # we dont really do anything with the price data so far.. so just accept it the way it comes.
    return result
