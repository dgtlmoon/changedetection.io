
from babel.numbers import parse_decimal
from changedetectionio.model.Watch import model as BaseWatch
from decimal import Decimal, InvalidOperation
from typing import Union
import re

# Processor capabilities
supports_visual_selector = True
supports_browser_steps = True
supports_text_filters_and_triggers = True
supports_text_filters_and_triggers_elements = True
supports_request_type = True
_price_re = re.compile(r"Price:\s*(\d+(?:\.\d+)?)", re.IGNORECASE)


# "10-20", "€10 - €20", "10 EUR - 20 EUR"
_PRICE_RANGE = re.compile(r'\d\D{0,5}[-\u2013\u2014]\D{0,5}\d')

# What price_parser is known to get wrong, parse_currency() reads these itself. Tested in test_restock_logic.py
# The numbers are issues at https://github.com/scrapinghub/price-parser/issues
_PRICE_PARSER_GETS_WRONG = re.compile(r"""
      ^\d*\.?\d+$                              # Already a plain number, "0.999" is read as 999 (46)
    | ^\D*\d{1,3}\.\d{3}(?:[^\d.,]\D*)?$      # One dotted group could be a decimal, "1.659 €" (fuel) is read as 1659 (46)
    | \d{4}[.,]\d{3}(?!\d)                     # Not grouped so these are decimals, "1299,000" is read as 1299000 (67)
    | \.\d{3},\d{3}(?!\d) | ,\d{3}\.\d{3}(?!\d)  # The last separator is the decimal one, "1,299.000" is read as 1299000 (63)
    | [^\W\d_]/?\.\d                          # The dot of a currency abbreviation, "Rs.39" is read as 0.39
    | ^\D*,\d                                 # No digit before the comma, ",89 €" is read as 89 (58)
    | \d\u2019\d                              # A typographic apostrophe, "CHF 1\u2019299" is read as 1 (61)
    | ^- | \s-\d                              # The sign is dropped, "-$5" is read as 5 (29)
""", re.VERBOSE)


class Restock(dict):

    # The one place price text becomes a number - keep it that way, don't strip to [^\d.] and float()
    # at the call site, that turns "39,99" into 3999 (#4493). Used by:
    #   processor.py _deduplicate_prices()                        (itemprop/JSON-LD prices)
    #   pure_python_extractor.py MicrodataExtractor, query_price_availability()
    #   plugins/llm_restock.py get_itemprop_availability_override() (price the LLM returns as a string)
    def parse_currency(self, raw_value: str) -> Union[float, None]:
        # "Rs.1299/-" is how whole rupees are written
        raw_value = re.sub(r'(?<=\d)\s*/-+', '', raw_value).strip()

        if not re.search(r'\d', raw_value):
            return None

        if _PRICE_RANGE.search(raw_value):
            # price_parser would silently take the first one
            raise ValueError(f"'{raw_value}' is a price range, not a single price")

        if not _PRICE_PARSER_GETS_WRONG.search(raw_value):
            # Imported here to keep it out of every instance's startup memory
            from price_parser import Price
            return Price.fromstring(raw_value).amount_float

        # Our own parser, only for what price_parser is known to get wrong - don't add new formats here
        # Clean and standardize the value (ie 1,400.00 should be 1400.00), even better would be store the whole thing as an integer.
        # A dot that ends a currency abbreviation ("Rs. 1299", "Rs.499", "1299 kr.", "B/.39") is not a decimal point
        standardized_value = re.sub(r'(?<=[^\W\d_])/?\.|(?<=[^\W\d_]/)\.', '', raw_value)
        # A dash in place of the cents ("39,-", "1.299,-", "39.-") means zero cents
        standardized_value = re.sub(r'(?<=\d)([.,])-+(?!\d)', r'\g<1>00', standardized_value)

        if ',' in standardized_value and '.' in standardized_value:
            # Identify the correct decimal separator
            if standardized_value.rfind('.') > standardized_value.rfind(','):
                standardized_value = standardized_value.replace(',', '')
            else:
                standardized_value = standardized_value.replace('.', '').replace(',', '.')
        elif re.fullmatch(r'\D*(\d{1,3}(,\d{3})+|\d{1,2}(,\d{2})+,\d{3})\D*', standardized_value):
            # Only thousands separators ie "1,299", or Indian lakh/crore grouping ie "1,29,900"
            standardized_value = standardized_value.replace(',', '')
        elif re.fullmatch(r'\D*\d{1,3}(\.\d{3}){2,}\D*', standardized_value):
            # Only thousands separators, dotted ie "1.299.000" (IDR, VND, CLP..), a single group ("1.299") could be a decimal so is left alone
            standardized_value = standardized_value.replace('.', '')
        else:
            standardized_value = standardized_value.replace(',', '.')

        # Remove any non-numeric characters except for the decimal point
        standardized_value = re.sub(r'[^\d.-]', '', standardized_value)

        if standardized_value:
            # Convert to float
            # @todo locale needs to be the locale of the webpage
            return float(parse_decimal(standardized_value, locale='en'))

        return None

    def __init__(self, *args, **kwargs):
        # Define default values
        default_values = {
            'in_stock': None,
            'price': None,
            'currency': None,
            'last_price': None  # price at the previous check - drives the % threshold and the watch-list up/down arrow
        }

        # Initialize the dictionary with default values
        super().__init__(default_values)

        # Update with any provided positional arguments (dictionaries)
        if args:
            if len(args) == 1 and isinstance(args[0], dict):
                self.update(args[0])
            else:
                raise ValueError("Only one positional argument of type 'dict' is allowed")

    def __setitem__(self, key, value):
        # Custom logic to handle setting price and last_price
        if key == 'price' or key == 'last_price':
            if isinstance(value, str):
                value = self.parse_currency(raw_value=value)

        super().__setitem__(key, value)

    def get_price_change_percent(self):
        """Signed % change of the current price vs last_price (the previous check's price),
        rounded to one decimal place (e.g. -18.0, 5.3). Returns None when it can't be computed -
        no/zero previous price, non-numeric values, or no change."""
        try:
            price = float(self.get('price'))
            prev = self.get('last_price')
            prev = float(prev) if prev is not None else None
        except (TypeError, ValueError):
            return None

        if prev is None or prev == 0:
            return None

        pct = round((price - prev) / prev * 100.0, 1)
        return pct if pct != 0 else None

# @todo - kinda bad, needs to be in its own DB
def get_price_from_history_str(history_str):
    m = _price_re.search(history_str)
    if not m:
        return None

    try:
        return str(Decimal(m.group(1)))
    except InvalidOperation:
        return None


class Watch(BaseWatch):
    def __init__(self, *arg, **kw):
        super().__init__(*arg, **kw)
        self['restock'] = Restock(kw['default']['restock']) if kw.get('default') and kw['default'].get('restock') else Restock()


    def clear_watch(self):
        super().clear_watch()
        self.update({'restock': Restock()})

    def extra_notification_token_values(self):
        values = super().extra_notification_token_values()
        # Copy so the derived 'previous_price' token added below doesn't mutate the stored restock object
        values['restock'] = dict(self.get('restock', {}))

        values['restock']['previous_price'] = None
        if self.history_n >= 2:
            history = self.history
            if history and len(history) >=2:
                """Unfortunately for now timestamp is stored as string key"""
                # Keys are stored oldest-first (ascending). worker.py saves the new snapshot
                # BEFORE sending the notification, so the newest key ([-1]) is the current check
                # and the previous check is the second-newest ([-2]). Guaranteed to exist here
                # because len(history) >= 2.
                sorted_keys = sorted(list(history), key=lambda x: int(x))

                price_str = self.get_history_snapshot(timestamp=sorted_keys[-2])
                if price_str:
                    values['restock']['previous_price'] = get_price_from_history_str(price_str)
        return values

    def extra_notification_token_placeholder_info(self):
        values = super().extra_notification_token_placeholder_info()

        values.append(('restock.price', "Price detected"))
        values.append(('restock.in_stock', "In stock status"))
        values.append(('restock.last_price', "Price at the previous check"))
        values.append(('restock.previous_price', "Previous price in history"))

        return values


def register_plugin_hooks(plugin_manager):
    """Called once at startup (processors.register_processor_plugin_hooks()): adds this processor's own
    hooks (hookspecs.py) and the built-in charts that implement them (plugins/default_charts.py)."""
    from . import hookspecs
    from .plugins import default_charts

    caller = getattr(plugin_manager.hook, 'restock_diff_watch_history_page_chart', None)
    if caller is None or caller.spec is None:
        plugin_manager.add_hookspecs(hookspecs)
    # 'builtin_' names are hidden from the active plugins list
    if not plugin_manager.is_registered(default_charts):
        plugin_manager.register(default_charts, 'builtin_restock_default_charts')
