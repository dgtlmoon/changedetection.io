async (options) => {

    let visualselector_xpath_selectors = options.visualselector_xpath_selectors
    let max_height = options.max_height
    // The text features (see textFeatures()) are only worked out for elements that start above this many
    // pixels from the top of the page and inside the browser width. A price is nearly always up there, and
    // it keeps this script fast and its output small on long pages.
    const enrich_max_top = options.enrich_max_top || 1600;
    const scanned_tags = new Set(visualselector_xpath_selectors.split(','));

    var scroll_y = 0;
    try {
        scroll_y = +document.documentElement.scrollTop || document.body.scrollTop
    } catch (e) {
        console.log(e);
    }

// Include the getXpath script directly, easier than fetching
    function getxpath(e) {
        var n = e;
        // A double quote cannot be expressed inside a double-quoted xpath literal, and an angle
        // bracket would carry page markup into whatever displays the selector later, so for those
        // ids build the positional path below instead of an unusable '//*[@id="..."]'.
        if (n && n.id && !/["<>]/.test(n.id)) return '//*[@id="' + n.id + '"]';
        for (var o = []; n && Node.ELEMENT_NODE === n.nodeType;) {
            for (var i = 0, r = !1, d = n.previousSibling; d;) d.nodeType !== Node.DOCUMENT_TYPE_NODE && d.nodeName === n.nodeName && i++, d = d.previousSibling;
            for (d = n.nextSibling; d;) {
                if (d.nodeName === n.nodeName) {
                    r = !0;
                    break
                }
                d = d.nextSibling
            }
            o.push((n.prefix ? n.prefix + ":" : "") + n.localName + (i || r ? "[" + (i + 1) + "]" : "")), n = n.parentNode
        }
        return o.length ? "/" + o.reverse().join("/") : ""
    }

    const findUpTag = (el) => {
        let r = el
        chained_css = [];
        depth = 0;

        //  Strategy 1: If it's an input, with name, and there's only one, prefer that
        if (el.name !== undefined && el.name.length) {
            var proposed = el.tagName + "[name=\"" + CSS.escape(el.name) + "\"]";
            var proposed_element = window.document.querySelectorAll(proposed);
            if (proposed_element.length) {
                if (proposed_element.length === 1) {
                    return proposed;
                } else {
                    // Some sites change ID but name= stays the same, we can hit it if we know the index
                    // Find all the elements that match and work out the input[n]
                    var n = Array.from(proposed_element).indexOf(el);
                    // Return a Playwright selector for nthinput[name=zipcode]
                    return proposed + " >> nth=" + n;
                }
            }
        }

        // Strategy 2: Keep going up until we hit an ID tag, imagine it's like  #list-widget div h4
        while (r.parentNode) {
            if (depth === 5) {
                break;
            }
            if ('' !== r.id) {
                chained_css.unshift("#" + CSS.escape(r.id));
                final_selector = chained_css.join(' > ');
                // Be sure theres only one, some sites have multiples of the same ID tag :-(
                if (window.document.querySelectorAll(final_selector).length === 1) {
                    return final_selector;
                }
                return null;
            } else {
                chained_css.unshift(r.tagName.toLowerCase());
            }
            r = r.parentNode;
            depth += 1;
        }
        return null;
    }


// @todo - if it's SVG or IMG, go into image diff mode

    var size_pos = [];
// after page fetch, inject this JS
// build a map of all elements and their positions (maybe that only include text?)
    var bbox;
    console.log(`Scanning for "${visualselector_xpath_selectors}"`);

    function collectVisibleElements(parent, visibleElements) {
        if (!parent) return; // Base case: if parent is null or undefined, return


        // Add the parent itself to the visible elements array if it's of the specified types
        const tagName = parent.tagName.toLowerCase();
        if (scanned_tags.has(tagName)) {
            visibleElements.push(parent);
        }

        // Iterate over the parent's children
        const children = parent.children;
        for (let i = 0; i < children.length; i++) {
            const child = children[i];
            const computedStyle = window.getComputedStyle(child);

            if (
                child.nodeType === Node.ELEMENT_NODE &&
                computedStyle.display !== 'none' &&
                computedStyle.visibility !== 'hidden' &&
                child.offsetWidth >= 0 &&
                child.offsetHeight >= 0 &&
                computedStyle.contentVisibility !== 'hidden'
            ) {
                // If the child is an element and is visible, recursively collect visible elements
                collectVisibleElements(child, visibleElements);
            }
        }
    }

// Create an array to hold the visible elements
    const visibleElementsArray = [];

// Call collectVisibleElements with the starting parent element
    collectVisibleElements(document.body, visibleElementsArray);


    // ---------------------------------------------------------------------------------------------
    // Text features, for finding the price of a product by how it looks (big, near the top, a number
    // with a currency). Only for elements above `enrich_max_top`, see the top of this file.
    //
    //   text             the element's text when it is short and has a digit, else not set
    //   textLength       length of the element's text
    //   hasDigit         there is a digit in it
    //   pcNumerical      how much of it is digits, 0-100
    //   hasDigitCurrency a digit near the start or end, and a currency
    //   textWidth        width of the text in px (not of the element), 0 when no digit
    //   textHeight       font size in px, 0 when no digit
    //   isPriceGroup     this element holds a price whose text is split over child elements, see below
    //   inPriceGroup     this element is one piece of such a price, use the isPriceGroup one instead
    //
    // "The element's text" is the text directly in it plus the text of children that are not scanned
    // themselves (<b>, <sup>, <bdi>...), so every piece of text belongs to exactly one element.
    // ---------------------------------------------------------------------------------------------
    const CURRENCY = '(?:[€£$¥₩₹₽₺₪฿₫₱₴₦₸₼₾\uFFE1\uFFE5\uFF04]|USD|EUR|GBP|JPY|AUD|CAD|CHF|CNY|SEK|NOK|DKK|PLN|CZK|HUF|INR|BRL|MXN|NZD|SGD|HKD|KRW|TRY|ZAR|RUB|ILS|THB|RM|RMB|Rs\\.?|Kč|kr|zł|R\\$|\u5143|\u5186|\uC6D0)';
    const AMOUNT = "(?:\\d{1,2}(?:,\\d{2})+,\\d{3}|\\d{1,3}(?:[.,'\u2019]\\d{3})+|\\d+)(?:[.,]\\d{1,2})?";
    // The whole text is one amount with a currency before and/or after it, spaces already taken out
    const PRICE_RE = new RegExp('^(?:' + CURRENCY + AMOUNT + CURRENCY + '?|' + AMOUNT + CURRENCY + ')$');
    // An amount with no cents yet: "$39", "1.299", "39 €"
    const WHOLE_AMOUNT_RE = new RegExp('^' + CURRENCY + "?(?:\\d{1,2}(?:,\\d{2})+,\\d{3}|\\d{1,3}(?:[.,'\u2019]\\d{3})+|\\d+)$");
    // A piece a price could be built from: only currency, digits and separators
    const PRICE_PIECE_RE = new RegExp("^(?:" + CURRENCY + "|[\\d.,'\u2019\\s])+$");
    const CURRENCY_RE = new RegExp(CURRENCY + '|,–');
    const CURRENCY_ONLY_RE = new RegExp('^' + CURRENCY + '$');
    const PRICE_GROUP_MAX_CHARS = 30;
    const PRICE_GROUP_MAX_PIECES = 8;
    const PRICE_GROUP_MAX_LEVELS_UP = 3;

    // Asked for several times per element (is it shown, its font), so kept
    const style_cache = new Map();

    function styleOf(el) {
        let style = style_cache.get(el);
        if (!style) {
            style = window.getComputedStyle(el);
            style_cache.set(el, style);
        }
        return style;
    }

    let measure_context = null;
    let measure_font = null;

    function textWidthInPx(text, font) {
        if (!measure_context) {
            measure_context = document.createElement('canvas').getContext('2d');
        }
        if (font !== measure_font) {
            // Setting the font is the slow part of measuring, and neighbours mostly share one
            measure_context.font = font;
            measure_font = font;
        }
        return measure_context.measureText(text).width;
    }

    // The pieces of text under `root`, as [{text, holder}], or null when it is more than a price could be.
    // own_only: don't go into children that are scanned themselves, they report their own text.
    function textPieces(root, own_only) {
        const pieces = [];
        let chars = 0;
        const walk = (el) => {
            for (let n = el.firstChild; n; n = n.nextSibling) {
                if (n.nodeType === Node.TEXT_NODE) {
                    const t = n.nodeValue.replace(/\s+/g, ' ').trim();
                    if (t) {
                        pieces.push({text: t, holder: el});
                        chars += t.length;
                        if (!own_only && (chars > PRICE_GROUP_MAX_CHARS || pieces.length > PRICE_GROUP_MAX_PIECES)) {
                            return false;
                        }
                    }
                } else if (n.nodeType === Node.ELEMENT_NODE) {
                    const tag = n.localName;
                    if (tag === 'script' || tag === 'style' || tag === 'noscript' || tag === 'template') continue;
                    if (own_only ? scanned_tags.has(tag) : isHiddenFromView(n)) continue;
                    if (walk(n) === false) return false;
                }
            }
        };
        return walk(root) === false ? null : pieces;
    }

    // Text for screen readers, a second copy of the price next to the one that is shown
    // (<span class="offscreen">$39.99</span>): not drawn, a 1px box, or clipped away
    function isHiddenFromView(el) {
        const style = styleOf(el);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return true;
        if (style.position === 'absolute' || style.position === 'fixed') {
            if (style.clip !== 'auto' || (style.clipPath && style.clipPath !== 'none')) return true;
            const r = el.getBoundingClientRect();
            if (r.width <= 1 || r.height <= 1) return true;
        }
        return false;
    }

    // Pieces -> the text they show. "$" "39" "." "99" is "$39.99". Cents in their own smaller element
    // with no separator, "$" "39" "99", are "$39.99" too, not "$3999".
    function joinPieces(pieces) {
        const joined = pieces.map(p => p.text).join('').replace(/\s+/g, ' ').trim();
        // The currency can come after the cents: "1199" "00" "DKK"
        let currency_after = '';
        let amount_pieces = pieces;
        if (pieces.length > 2 && CURRENCY_ONLY_RE.test(pieces[pieces.length - 1].text.trim())) {
            currency_after = pieces[pieces.length - 1].text.trim();
            amount_pieces = pieces.slice(0, -1);
        }
        if (amount_pieces.length < 2) return joined;
        const last = amount_pieces[amount_pieces.length - 1];
        if (!/^\d{2}$/.test(last.text)) return joined;
        const before = amount_pieces.slice(0, -1).map(p => p.text).join('').replace(/[\s\u00a0]/g, '');
        if (!WHOLE_AMOUNT_RE.test(before)) return joined;
        const size = (el) => parseFloat(styleOf(el).fontSize) || 0;
        const biggest = Math.max(...amount_pieces.slice(0, -1).map(p => size(p.holder)));
        if (size(last.holder) >= biggest) return joined;
        return before + '.' + last.text + currency_after;
    }

    const isPriceText = (text) => PRICE_RE.test(text.replace(/[\s\u00a0]/g, ''));
    // A short word with no number in it that is not a currency, next to a price: "Price", "Now", "from", "inc. VAT"
    const LABEL_PIECE_RE = new RegExp('^(?!(?:' + CURRENCY + ')$)[^\\d]{1,12}$');
    const isLabelPiece = (text) => LABEL_PIECE_RE.test(text.replace(/[\s\u00a0]/g, ''));

    // A price with no currency anywhere near it, "22" and next to it a much smaller "59": the smaller cents are what
    // says that it is a price, so only exactly that. Two numbers of one size next to each other are not joined.
    const SMALL_CENTS_AT_MOST = 0.8;

    function isAmountWithSmallCents(pieces, text) {
        if (!/^\d{1,5}[.,]\d{2}$/.test(text.replace(/[\s\u00a0]/g, ''))) return false;
        // The separator can be a piece of its own: "22" "," "59"
        const numbers = pieces.filter(p => !/^[.,]$/.test(p.text.trim()));
        if (numbers.length !== 2 || pieces.length - numbers.length > 1) return false;
        if (!/^\d{1,5}$/.test(numbers[0].text.trim()) || !/^\d{2}$/.test(numbers[1].text.trim())) return false;
        const whole = parseFloat(styleOf(numbers[0].holder).fontSize) || 0;
        const cents = parseFloat(styleOf(numbers[1].holder).fontSize) || 0;
        return whole > 0 && cents > 0 && cents <= whole * SMALL_CENTS_AT_MOST;
    }

    // A line through the text: the price it was. Pages do it in many ways:
    //  - text-decoration, from a tag or a class. The line is drawn by the element that has the style, also over the
    //    text of the elements in it, and is not in their own computed style: look a few levels up.
    //  - <s>, <del> or <strike> where a stylesheet took the line away, it still says the same
    //  - a thin bar or a border drawn over the text by ::before or ::after
    const STRUCK_TAGS = new Set(['s', 'del', 'strike']);
    const struck_cache = new Map();

    function hasLineDrawnOver(el) {
        for (const pseudo of ['::after', '::before']) {
            const style = window.getComputedStyle(el, pseudo);
            if (!style || style.content === 'none' || style.content === 'normal' || style.display === 'none') continue;
            if (style.position !== 'absolute') continue;
            const height = parseFloat(style.height);
            const border = Math.max(parseFloat(style.borderTopWidth) || 0, parseFloat(style.borderBottomWidth) || 0);
            const filled = style.backgroundColor !== 'rgba(0, 0, 0, 0)' && style.backgroundColor !== 'transparent';
            // A bar of a few pixels, or nothing but a border, wider than it is high
            if (height <= 3 && (border > 0 || (filled && height > 0)) && !(parseFloat(style.width) <= 3)) return true;
        }
        return false;
    }

    function isStruckThrough(el) {
        const start = el;
        if (struck_cache.has(start)) return struck_cache.get(start);
        let struck = false;
        for (let level = 0; el && el !== document.body && level < 4 && !struck; level++, el = el.parentElement) {
            struck = STRUCK_TAGS.has(el.localName)
                || (styleOf(el).textDecorationLine || '').includes('line-through')
                // Only on the element itself and the one around it: a bar higher up is a divider, not a strike
                || (level < 2 && hasLineDrawnOver(el));
        }
        struck_cache.set(start, struck);
        return struck;
    }

    // The text of an element can be a price and words around it that are not in an element that is scanned:
    //   <span class="current-price">$202.40<br><em>inc. tax for local customers</em></span>
    //   <div><sale-price>$483.65</sale-price><compare-at-price><s>$665.00</s></compare-at-price></div>
    // Together that is too long to be a price, or two prices run into one. When exactly one piece is a price that is
    // not struck through and no other piece has a number in it, that piece is what the element says.
    function thePricePiece(pieces) {
        if (pieces.length < 2) return null;
        const prices = [];
        for (const piece of pieces) {
            if (isPriceText(piece.text)) {
                prices.push(piece);
            } else if (/\d/.test(piece.text)) {
                return null;
            }
        }
        if (!prices.length) return null;
        const not_struck = prices.filter(p => !isStruckThrough(p.holder));
        if (not_struck.length === 1) return not_struck[0];
        return (!not_struck.length && prices.length === 1) ? prices[0] : null;
    }

    function textFeatures(text, pieces) {
        // Nothing looks for a price where there is no digit: no size or measuring for those, which is
        // most of the elements and a good part of the data
        if (!/\d/.test(text) || !pieces.length) {
            return {textLength: text.length, hasDigit: false};
        }
        const features = {
            textLength: text.length,
            hasDigit: true,
            pcNumerical: text.length ? Math.round(100 * (text.match(/\d/g) || []).length / text.length) : 0,
            hasDigitCurrency: (/\d/.test(text.slice(0, 6)) || /\d/.test(text.slice(-6))) && CURRENCY_RE.test(text),
            textWidth: 0,
            textHeight: 0,
        };

        // Styled as the biggest piece: in a split price that is the whole part, not the "$" or the cents
        let style = null, font_size = -1, biggest_holder = null;
        for (const piece of pieces) {
            const s = styleOf(piece.holder);
            const px = parseFloat(s.fontSize) || 0;
            if (px > font_size) {
                style = s;
                font_size = px;
                biggest_holder = piece.holder;
            }
        }
        features.fontSize = style.getPropertyValue('font-size');
        if (isStruckThrough(biggest_holder)) {
            // The price it was before: <s>$49.99</s>, or a line through it from a class
            features.strike = true;
        }
        let width = 0;
        for (const piece of pieces) {
            width += textWidthInPx(piece.text, styleOf(piece.holder).font);
        }
        features.textWidth = Math.round(width);
        features.textHeight = Math.round(font_size);
        if (text.length <= PRICE_GROUP_MAX_CHARS) {
            features.text = text;
        }
        return features;
    }

    // A price split over elements, with a hidden copy for screen readers next to it,
    //   <span class="price"><span class="offscreen">$39.99</span><span aria-hidden="true">
    //     <span class="price-symbol">$</span><span class="price-whole">39<span class="price-decimal">.</span></span>
    //     <span class="price-fraction">99</span></span></span>
    // has no element that reads "$39.99" by its own text: the biggest text is "39", the cents are "99".
    // From a piece ("$", "39", "99") go up, at most PRICE_GROUP_MAX_LEVELS_UP, to the element whose
    // visible text is exactly one price, the smallest one that has all of it. That is checked against
    // the text, not assumed from the structure: "one level up" is right for one site and wrong for the next.
    const price_group_cache = new Map();

    function priceGroupAt(el) {
        if (price_group_cache.has(el)) return price_group_cache.get(el);
        let result = null;
        const pieces = textPieces(el, false);
        if (pieces === null) {
            result = false;  // Too much text, nothing above it can be a price either
        } else if (pieces.length > 1) {
            // A word before or after the price is not part of it: "Price" "1199" "00" "DKK", "Now" "$" "39" "99"
            let from = 0, to = pieces.length;
            while (from < to && isLabelPiece(pieces[from].text)) from++;
            while (to > from && isLabelPiece(pieces[to - 1].text)) to--;
            const price_pieces = (from || to < pieces.length) ? pieces.slice(from, to) : pieces;
            if (price_pieces.length > 1) {
                const text = joinPieces(price_pieces);
                if (isPriceText(text) || isAmountWithSmallCents(price_pieces, text)) {
                    result = {text: text.replace(/\s*([.,])\s*/, '$1'), pieces: price_pieces};
                }
            }
        }
        price_group_cache.set(el, result);
        return result;
    }

    function findPriceGroup(piece_element) {
        let found = null;
        let el = piece_element;
        for (let level = 0; el && el !== document.body && level <= PRICE_GROUP_MAX_LEVELS_UP; level++) {
            const group = priceGroupAt(el);
            if (group === false) break;
            // Higher up only when that adds to the price ("$39" then "$39.99"), not for a wrapper
            // around the same text
            if (group && (!found || group.text !== found.text)) {
                found = {element: el, text: group.text, pieces: group.pieces};
            }
            el = el.parentElement;
        }
        return found;
    }

    function elementInfo(element) {
        const bbox = element.getBoundingClientRect();

        // Skip really small ones, and where width or height ==0
        if (bbox['width'] * bbox['height'] < 10) {
            return null;
        }

        // Don't include elements that are offset from canvas
        if (bbox['top'] + scroll_y < 0 || bbox['left'] < 0) {
            return null;
        }

        if (Math.floor(bbox['top']) + scroll_y > max_height) {
            return null;
        }

        // @todo the getXpath kind of sucks, it doesnt know when there is for example just one ID sometimes
        // it should not traverse when we know we can anchor off just an ID one level up etc..
        // maybe, get current class or id, keep traversing up looking for only class or id until there is just one match

        // 1st primitive - if it has class, try joining it all and select, if theres only one.. well thats us.
        let xpath_result = false;
        try {
            var d = findUpTag(element);
            if (d) {
                xpath_result = d;
            }
        } catch (e) {
            console.log(e);
        }
        // You could swap it and default to getXpath and then try the smarter one
        // default back to the less intelligent one
        if (!xpath_result) {
            try {
                // I've seen sites where this doesnt work
                // ReferenceError: getXPath is not defined at eval (eval at evaluate (:152:29), <anonymous>:67:20) at UtilityScript.evaluate (<anonymous>:159:18) at UtilityScript.<anonymous> (<anonymous>:1:44)
                xpath_result = getxpath(element);
            } catch (e) {
                console.log(e);
                return null;
            }
        }

        const computedStyle = styleOf(element);
        const tag = element.tagName ? element.tagName.toLowerCase() : '';

        return {
            xpath: xpath_result,
            width: Math.round(bbox['width']),
            height: Math.round(bbox['height']),
            left: Math.floor(bbox['left']),
            top: Math.floor(bbox['top']) + scroll_y,
            // tagName used by Browser Steps
            tagName: tag,
            // tagtype used by Browser Steps
            tagtype: (tag === 'input' && element.type) ? element.type.toLowerCase() : '',
            isClickable: computedStyle.cursor === "pointer",
            // Used by the price element trainer, as are the text features
            fontSize: computedStyle.getPropertyValue('font-size'),
            hasDigitCurrency: false,
            label: "not-interesting", // A placeholder, the actual labels for training are done by hand for now
        };
    }

    const info_of = new Map();
    const enriched = [];

    visibleElementsArray.forEach(function (element) {
        const info = elementInfo(element);
        if (!info) {
            return;
        }
        size_pos.push(info);
        info_of.set(element, info);

        if (info.top > enrich_max_top || info.left >= window.innerWidth || isHiddenFromView(element)) {
            return;
        }
        let pieces = textPieces(element, true);
        let text = joinPieces(pieces);
        if (pieces.length > 1 && /\d/.test(text) && !isPriceText(text)) {
            const price = thePricePiece(pieces);
            if (price) {
                pieces = [price];
                text = price.text;
            }
        }
        Object.assign(info, textFeatures(text, pieces));
        enriched.push({element: element, text: text});
    });

    // Split prices: give the element that holds the whole price the features of the whole price
    const price_groups = new Map();
    for (const item of enriched) {
        if (!item.text || item.text.length > 12 || !PRICE_PIECE_RE.test(item.text)) {
            continue;
        }
        const group = findPriceGroup(item.element);
        if (group && !price_groups.has(group.element)) {
            price_groups.set(group.element, group);
        }
    }
    price_groups.forEach(function (group, element) {
        let info = info_of.get(element);
        if (!info) {
            // Not a tag that is scanned, or it was too small to list: list it for the price
            info = elementInfo(element);
            if (!info) {
                return;
            }
            size_pos.push(info);
            info_of.set(element, info);
        }
        Object.assign(info, textFeatures(group.text, group.pieces));
        info.hasDigitCurrency = CURRENCY_RE.test(group.text);
        info.isPriceGroup = true;
    });
    // The pieces, and a smaller group that sits inside a bigger one, are not the price themselves
    price_groups.forEach(function (group, element) {
        for (const child of element.querySelectorAll('*')) {
            const child_info = info_of.get(child);
            if (child_info) {
                child_info.inPriceGroup = true;
                delete child_info.isPriceGroup;
            }
        }
    });


// Inject the current one set in the include_filters, which may be a CSS rule
// used for displaying the current one in VisualSelector, where its not one we generated.
    if (include_filters.length) {
        let results;
        // Foreach filter, go and find it on the page and add it to the results so we can visualise it again
        for (const f of include_filters) {
            bbox = false;

            if (!f.length) {
                console.log("xpath_element_scraper: Empty filter, skipping");
                continue;
            }

            try {
                // is it xpath?
                if (f.startsWith('/') || f.startsWith('xpath')) {
                    var qry_f = f.replace(/xpath(:|\d:)/, '')
                    console.log("[xpath] Scanning for included filter " + qry_f)
                    let xpathResult = document.evaluate(qry_f, document, null, XPathResult.ORDERED_NODE_SNAPSHOT_TYPE, null);
                    results = [];
                    for (let i = 0; i < xpathResult.snapshotLength; i++) {
                        results.push(xpathResult.snapshotItem(i));
                    }
                } else {
                    console.log("[css] Scanning for included filter " + f)
                    console.log("[css] Scanning for included filter " + f);
                    results = document.querySelectorAll(f);
                }
            } catch (e) {
                // Maybe catch DOMException and alert?
                console.log("xpath_element_scraper: Exception selecting element from filter " + f);
                console.log(e);
            }

            if (results != null && results.length) {

                // Iterate over the results
                results.forEach(node => {
                    // Try to resolve //something/text() back to its /something so we can atleast get the bounding box
                    try {
                        if (typeof node.nodeName == 'string' && node.nodeName === '#text') {
                            node = node.parentElement
                        }
                    } catch (e) {
                        console.log(e)
                        console.log("xpath_element_scraper: #text resolver")
                    }

                    // #1231 - IN the case XPath attribute filter is applied, we will have to traverse up and find the element.
                    if (typeof node.getBoundingClientRect == 'function') {
                        bbox = node.getBoundingClientRect();
                        console.log("xpath_element_scraper: Got filter element, scroll from top was " + scroll_y)
                    } else {
                        try {
                            // Try and see we can find its ownerElement
                            bbox = node.ownerElement.getBoundingClientRect();
                            console.log("xpath_element_scraper: Got filter by ownerElement element, scroll from top was " + scroll_y)
                        } catch (e) {
                            console.log(e)
                            console.log("xpath_element_scraper: error looking up node.ownerElement")
                        }
                    }

                    if (bbox && bbox['width'] > 0 && bbox['height'] > 0) {
                        size_pos.push({
                            xpath: f,
                            width: parseInt(bbox['width']),
                            height: parseInt(bbox['height']),
                            left: parseInt(bbox['left']),
                            top: parseInt(bbox['top']) + scroll_y,
                            highlight_as_custom_filter: true
                        });
                    }
                });
            }
        }
    }

// Sort the elements so we find the smallest one first, in other words, we find the smallest one matching in that area
// so that we dont select the wrapping element by mistake and be unable to select what we want
    size_pos.sort((a, b) => (a.width * a.height > b.width * b.height) ? 1 : -1)

// browser_width required for proper scaling in the frontend
    // Return as a string to save playwright for juggling thousands of objects
    return JSON.stringify({'size_pos': size_pos, 'browser_width': window.innerWidth});
}

