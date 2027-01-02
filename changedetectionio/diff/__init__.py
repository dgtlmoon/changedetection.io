"""
Diff rendering module for change detection.

This module provides functions for rendering differences between text content,
with support for various output formats and tokenization strategies.
"""

import difflib
from typing import List, Iterator, Union
from loguru import logger
import diff_match_patch as dmp_module
from rapidfuzz.distance.Indel import normalized_similarity
import re
import time

from .tokenizers import TOKENIZERS, tokenize_words_and_html

# Remember! gmail, outlook etc dont support <style> must be inline.
# Gmail: strips <ins> and <del> tags entirely.
# This is for the WHOLE line background style
REMOVED_STYLE = "background-color: #fadad7; color: #b30000;"
ADDED_STYLE = "background-color: #eaf2c2; color: #406619;"
HTML_REMOVED_STYLE = REMOVED_STYLE  # Export alias for handler.py
HTML_ADDED_STYLE = ADDED_STYLE      # Export alias for handler.py

# Darker backgrounds for nested highlighting (changed parts within lines)
REMOVED_INNER_STYLE = "background-color: #ff867a; color: #111;"
ADDED_INNER_STYLE = "background-color: #b2e841; color: #444;"
HTML_CHANGED_STYLE = REMOVED_STYLE
HTML_CHANGED_INTO_STYLE = ADDED_STYLE

# Placemarker constants - these get replaced by apply_service_tweaks() in handler.py
# Something that cant get escaped to HTML by accident
REMOVED_PLACEMARKER_OPEN = '@removed_PLACEMARKER_OPEN'
REMOVED_PLACEMARKER_CLOSED = '@removed_PLACEMARKER_CLOSED'

ADDED_PLACEMARKER_OPEN = '@added_PLACEMARKER_OPEN'
ADDED_PLACEMARKER_CLOSED = '@added_PLACEMARKER_CLOSED'

CHANGED_PLACEMARKER_OPEN = '@changed_PLACEMARKER_OPEN'
CHANGED_PLACEMARKER_CLOSED = '@changed_PLACEMARKER_CLOSED'

CHANGED_INTO_PLACEMARKER_OPEN = '@changed_into_PLACEMARKER_OPEN'
CHANGED_INTO_PLACEMARKER_CLOSED = '@changed_into_PLACEMARKER_CLOSED'

# Compiled regex patterns for performance
WHITESPACE_NORMALIZE_RE = re.compile(r'\s+')

# Word-diffing a same-size replaced block costs one diff_main() call per line, and that call's cost
# grows with the line's length, so the budget is counted in characters (both sides of every paired
# line) across the whole document. A block that would go past it keeps the whole-block view, which
# keeps the worst case bounded however many or however long the lines are. ~200k characters is about
# 1,000 table rows or 10 lines of 10k characters. Single replaced lines don't count against it.
WORD_DIFF_MAX_PAIRED_CHARS = 200_000
# A paired line is only word-diffed when it still resembles the line it replaced. Below this floor
# the two lines are unrelated (a row inserted at the top, a dropped row) and word-diffing them just
# mashes two different rows together, which reads worse than the whole old-line / new-line view.
# Similarity is always measured with whitespace collapsed, so pairing doesn't depend on the
# "Ignore Whitespace" display setting.
WORD_DIFF_MIN_LINE_SIMILARITY = 0.5
# Above this a pair is treated as the same line changed in place and word-diffed without the
# (more expensive) moved-row check below.
WORD_DIFF_SAME_LINE_SIMILARITY = 0.9
# For a pair in between, we look this many lines either side for a better partner. If the before
# line matches some other after line in the block better than the one across from it, the row moved
# (a reorder), so we keep the block view instead of word-diffing two different rows. The window
# keeps the check O(n·W) instead of O(n²); realistic reorders move a row only a few places.
WORD_DIFF_MOVE_SCAN_WINDOW = 25

# Regexes built from the constants above — no brittle hardcoded strings
_EXTRACT_REMOVED_RE = re.compile(
    re.escape(REMOVED_PLACEMARKER_OPEN) + r'(.*?)' + re.escape(REMOVED_PLACEMARKER_CLOSED)
    + r'|' +
    re.escape(CHANGED_PLACEMARKER_OPEN) + r'(.*?)' + re.escape(CHANGED_PLACEMARKER_CLOSED)
)
_EXTRACT_ADDED_RE = re.compile(
    re.escape(ADDED_PLACEMARKER_OPEN) + r'(.*?)' + re.escape(ADDED_PLACEMARKER_CLOSED)
    + r'|' +
    re.escape(CHANGED_INTO_PLACEMARKER_OPEN) + r'(.*?)' + re.escape(CHANGED_INTO_PLACEMARKER_CLOSED)
)


def _extract_fragments(pattern, raw_diff: str) -> str:
    # A word diff puts the space between two words inside the marker (" USD"), the token is only the value
    fragments = (next((g for g in m.groups() if g is not None), '').strip() for m in pattern.finditer(raw_diff))
    return '\n'.join(f for f in fragments if f)


def extract_changed_from(raw_diff: str) -> str:
    """Extract only the removed/changed-from fragments from a raw diff string.

    Useful for {{diff_changed_from}} — gives just the old value (e.g. old price),
    not the full surrounding line. Multiple fragments joined with newlines.
    """
    return _extract_fragments(_EXTRACT_REMOVED_RE, raw_diff)


def extract_changed_to(raw_diff: str) -> str:
    """Extract only the added/changed-into fragments from a raw diff string.

    Useful for {{diff_changed_to}} — gives just the new value (e.g. new price),
    not the full surrounding line. Multiple fragments joined with newlines.
    """
    return _extract_fragments(_EXTRACT_ADDED_RE, raw_diff)


def _drop_whitespace_only_changes(diffs: list) -> list:
    """With ignore_junk, a whitespace difference is not a real change. Keep the new line's spacing
    but don't highlight it: drop removed whitespace, keep added whitespace as plain (equal) text,
    and peel whitespace off the edges of a mixed change chunk so a stray padding space next to a
    real change (e.g. "Value:  100" -> "Value: 200") doesn't get wrapped in with the changed word.
    Whitespace that is identical on both sides is already op==0 and passes through untouched, which
    is what preserves column alignment."""
    out = []
    for op, text in diffs:
        if op == 0:
            out.append((0, text))
            continue
        core = text.strip()
        if not core:
            # Whole chunk is whitespace: drop a deletion, keep an insertion as the new spacing.
            if op == 1:
                out.append((0, text))
            continue
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        # Edge whitespace is padding, not part of the change: keep it (as equal) for an insertion so
        # the new spacing survives; drop it for a deletion.
        if op == 1 and lead:
            out.append((0, lead))
        out.append((op, core))
        if op == 1 and trail:
            out.append((0, trail))
    return out


def render_inline_word_diff(before_line: str, after_line: str, ignore_junk: bool = False, markdown_style: str = None, tokenizer: str = 'words_and_html', include_change_type_prefix: bool = True) -> tuple[str, bool]:
    """
    Render word-level differences between two lines inline using diff-match-patch library.

    Args:
        before_line: Original line text
        after_line: Modified line text
        ignore_junk: Ignore whitespace-only changes
        markdown_style: Unused (kept for backwards compatibility)
        tokenizer: Name of tokenizer to use from TOKENIZERS registry (default: 'words_and_html')

    Returns:
        tuple[str, bool]: (diff output with inline word-level highlighting, has_changes flag)
    """
    # Use diff-match-patch with word-level tokenization
    # Strategy: Use linesToChars to treat words as atomic units
    dmp = dmp_module.diff_match_patch()

    # Get the tokenizer function from the registry
    tokenizer_func = TOKENIZERS.get(tokenizer, tokenize_words_and_html)

    # Always tokenize the ORIGINAL text so the output keeps the real spacing and column
    # alignment. With ignore_junk we still don't want whitespace-only differences to show as
    # changes, but that's handled below by neutralising whitespace-only diff ops, not by
    # normalising the text we emit (which would collapse the padding between columns).
    before_tokens = tokenizer_func(before_line)
    after_tokens = tokenizer_func(after_line or ' ')

    # Create mappings for linesToChars (using it for word-mode)
    # End every token with a newline so each "line" is a token. A plain '\n'.join() leaves the
    # last token without one, so "10" at the end of a line and "10" in the middle of the other
    # line became different "lines" and the unchanged word showed as removed and added again.
    before_text = ''.join(f'{token}\n' for token in before_tokens)
    after_text = ''.join(f'{token}\n' for token in after_tokens)

    # Use linesToChars for word-mode diffing
    lines_result = dmp.diff_linesToChars(before_text, after_text)
    line_before, line_after, line_array = lines_result

    # Perform diff on the encoded strings
    diffs = dmp.diff_main(line_before, line_after, False)

    # Convert back to original text
    dmp.diff_charsToLines(diffs, line_array)

    # Remove the newlines we added for tokenization
    diffs = [(op, text.replace('\n', '')) for op, text in diffs]

    # DON'T apply semantic cleanup here - it would break token boundaries
    # (e.g., "63" -> "66" would become "6" + "3" vs "6" + "6")
    # We want to preserve the tokenizer's word boundaries

    if ignore_junk:
        diffs = _drop_whitespace_only_changes(diffs)

    # Check if there are any changes
    has_changes = any(op != 0 for op, _ in diffs)

    if ignore_junk and not has_changes:
        return after_line, False

    # Check if the whole line is replaced (no unchanged content)
    whole_line_replaced = not any(op == 0 and text.strip() for op, text in diffs)

    # Build the output using placemarkers
    # When whole line is replaced, wrap entire removed content once and entire added content once
    if whole_line_replaced:
        removed_tokens = []
        added_tokens = []

        for op, text in diffs:
            if op == 0:  # Equal (e.g., whitespace tokens in common positions)
                # Include in both removed and added to preserve spacing
                removed_tokens.append(text)
                added_tokens.append(text)
            elif op == -1:  # Deletion
                removed_tokens.append(text)
            elif op == 1:  # Insertion
                added_tokens.append(text)

        # Join all tokens and wrap the entire string once for removed, once for added
        result_parts = []

        if removed_tokens:
            removed_full = ''.join(removed_tokens).rstrip()
            trailing_removed = ''.join(removed_tokens)[len(removed_full):] if len(''.join(removed_tokens)) > len(removed_full) else ''
            if include_change_type_prefix:
                result_parts.append(f'{CHANGED_PLACEMARKER_OPEN}{removed_full}{CHANGED_PLACEMARKER_CLOSED}{trailing_removed}')
            else:
                result_parts.append(f'{removed_full}{trailing_removed}')

        if added_tokens:
            if result_parts:  # Add newline between removed and added
                result_parts.append('\n')
            added_full = ''.join(added_tokens).rstrip()
            trailing_added = ''.join(added_tokens)[len(added_full):] if len(''.join(added_tokens)) > len(added_full) else ''
            if include_change_type_prefix:
                result_parts.append(f'{CHANGED_INTO_PLACEMARKER_OPEN}{added_full}{CHANGED_INTO_PLACEMARKER_CLOSED}{trailing_added}')
            else:
                result_parts.append(f'{added_full}{trailing_added}')

        return ''.join(result_parts), has_changes
    else:
        # Inline changes within the line
        result_parts = []
        for op, text in diffs:
            if op == 0:  # Equal
                result_parts.append(text)
            elif op == 1:  # Insertion
                if not include_change_type_prefix:
                    result_parts.append(text)
                else:
                    # Don't wrap empty content (e.g., whitespace-only tokens after rstrip)
                    content = text.rstrip()
                    trailing = text[len(content):] if len(text) > len(content) else ''
                    if content:
                        result_parts.append(f'{ADDED_PLACEMARKER_OPEN}{content}{ADDED_PLACEMARKER_CLOSED}{trailing}')
                    else:
                        result_parts.append(trailing)
            elif op == -1:  # Deletion
                if not include_change_type_prefix:
                    result_parts.append(text)
                else:
                    # Don't wrap empty content (e.g., whitespace-only tokens after rstrip)
                    content = text.rstrip()
                    trailing = text[len(content):] if len(text) > len(content) else ''
                    if content:
                        result_parts.append(f'{REMOVED_PLACEMARKER_OPEN}{content}{REMOVED_PLACEMARKER_CLOSED}{trailing}')
                    else:
                        result_parts.append(trailing)

        return ''.join(result_parts), has_changes


def render_nested_line_diff(before_line: str, after_line: str, ignore_junk: bool = False, tokenizer: str = 'words_and_html') -> tuple[str, str, bool]:
    """
    Render line-level differences with nested highlighting for changed parts.

    Returns two separate lines:
    - Before line: light red background with dark red on removed parts
    - After line: light green background with dark green on added parts

    Args:
        before_line: Original line text
        after_line: Modified line text
        ignore_junk: Ignore whitespace-only changes
        tokenizer: Name of tokenizer to use from TOKENIZERS registry

    Returns:
        tuple[str, str, bool]: (before_with_highlights, after_with_highlights, has_changes)
    """
    # Normalize whitespace if ignore_junk is enabled
    if ignore_junk:
        before_normalized = WHITESPACE_NORMALIZE_RE.sub(' ', before_line)
        after_normalized = WHITESPACE_NORMALIZE_RE.sub(' ', after_line)
    else:
        before_normalized = before_line
        after_normalized = after_line

    # Use diff-match-patch with word-level tokenization
    dmp = dmp_module.diff_match_patch()

    # Get the tokenizer function from the registry
    tokenizer_func = TOKENIZERS.get(tokenizer, tokenize_words_and_html)

    # Tokenize both lines
    before_tokens = tokenizer_func(before_normalized)
    after_tokens = tokenizer_func(after_normalized or ' ')

    # Create mappings for linesToChars, every token ends with a newline (see render_inline_word_diff)
    before_text = ''.join(f'{token}\n' for token in before_tokens)
    after_text = ''.join(f'{token}\n' for token in after_tokens)

    # Use linesToChars for word-mode diffing
    lines_result = dmp.diff_linesToChars(before_text, after_text)
    line_before, line_after, line_array = lines_result

    # Perform diff on the encoded strings
    diffs = dmp.diff_main(line_before, line_after, False)

    # Convert back to original text
    dmp.diff_charsToLines(diffs, line_array)

    # Remove the newlines we added for tokenization
    diffs = [(op, text.replace('\n', '')) for op, text in diffs]

    # DON'T apply semantic cleanup here - it would break token boundaries
    # (e.g., "63" -> "66" would become "6" + "3" vs "6" + "6")
    # We want to preserve the tokenizer's word boundaries

    # Check if there are any changes
    has_changes = any(op != 0 for op, _ in diffs)

    if ignore_junk and not has_changes:
        return before_line, after_line, False

    # Build the before line (with nested highlighting for removed parts)
    before_parts = []
    for op, text in diffs:
        if op == 0:  # Equal
            before_parts.append(text)
        elif op == -1:  # Deletion (in before)
            before_parts.append(f'<span style="{REMOVED_INNER_STYLE}">{text}</span>')
        # Skip insertions (op == 1) for the before line

    before_content = ''.join(before_parts)

    # Build the after line (with nested highlighting for added parts)
    after_parts = []
    for op, text in diffs:
        if op == 0:  # Equal
            after_parts.append(text)
        elif op == 1:  # Insertion (in after)
            after_parts.append(f'<span style="{ADDED_INNER_STYLE}">{text}</span>')
        # Skip deletions (op == -1) for the after line

    after_content = ''.join(after_parts)

    # Wrap content with placemarkers (inner HTML highlighting is preserved)
    before_html = f'{CHANGED_PLACEMARKER_OPEN}{before_content}{CHANGED_PLACEMARKER_CLOSED}'
    after_html = f'{CHANGED_INTO_PLACEMARKER_OPEN}{after_content}{CHANGED_INTO_PLACEMARKER_CLOSED}'

    return before_html, after_html, has_changes


def same_slicer(lst: List[str], start: int, end: int) -> List[str]:
    """Return a slice of the list, or a single element if start == end."""
    return lst[start:end] if start != end else [lst[start]]

def _line_level_replace(before_lines: List[str], after_lines: List[str], include_change_type_prefix: bool) -> List[str]:
    """Render replaced lines as the whole old lines followed by the whole new lines."""
    if include_change_type_prefix:
        return [f'{CHANGED_PLACEMARKER_OPEN}{line}{CHANGED_PLACEMARKER_CLOSED}' for line in before_lines] + \
               [f'{CHANGED_INTO_PLACEMARKER_OPEN}{line}{CHANGED_INTO_PLACEMARKER_CLOSED}' for line in after_lines]
    return before_lines + after_lines

def customSequenceMatcher(
    before: List[str],
    after: List[str],
    include_equal: bool = False,
    include_removed: bool = True,
    include_added: bool = True,
    include_replaced: bool = True,
    include_change_type_prefix: bool = True,
    word_diff: bool = False,
    context_lines: int = 0,
    case_insensitive: bool = False,
    ignore_junk: bool = False,
    tokenizer: str = 'words_and_html'
) -> Iterator[List[str]]:
    """
    Compare two sequences and yield differences based on specified parameters.

    Args:
        before (List[str]): Original sequence
        after (List[str]): Modified sequence
        include_equal (bool): Include unchanged parts
        include_removed (bool): Include removed parts
        include_added (bool): Include added parts
        include_replaced (bool): Include replaced parts
        include_change_type_prefix (bool): Add prefixes to indicate change types
        word_diff (bool): Use word-level diffing for replaced lines (controls inline rendering)
        context_lines (int): Number of unchanged lines to show around changes (like grep -C)
        case_insensitive (bool): Perform case-insensitive comparison
        ignore_junk (bool): Ignore whitespace-only changes
        tokenizer (str): Name of tokenizer to use from TOKENIZERS registry (default: 'words_and_html')

    Yields:
        List[str]: Differences between sequences
    """
    # Prepare sequences for comparison (lowercase if case-insensitive, normalize whitespace if ignore_junk)
    def prepare_line(line):
        if case_insensitive:
            line = line.lower()
        if ignore_junk:
            # Normalize whitespace: replace multiple spaces/tabs with single space
            line = WHITESPACE_NORMALIZE_RE.sub(' ', line)
        return line

    # Key used only to score how alike a paired-up before/after line are. Whitespace is always
    # collapsed here (independent of ignore_junk) so that column padding never inflates the score
    # and the pairing decision is the same whether or not "Ignore Whitespace" is on.
    def similarity_key(line):
        if case_insensitive:
            line = line.lower()
        return WHITESPACE_NORMALIZE_RE.sub(' ', line).strip()

    compare_before = [prepare_line(line) for line in before]
    compare_after = [prepare_line(line) for line in after]

    cruncher = difflib.SequenceMatcher(isjunk=lambda x: x in " \t", a=compare_before, b=compare_after)

    # When context_lines is set and include_equal is False, we need to track which equal lines to include
    if context_lines > 0 and not include_equal:
        opcodes = list(cruncher.get_opcodes())
        # Mark equal ranges that should be included based on context
        included_equal_ranges = set()

        for i, (tag, alo, ahi, blo, bhi) in enumerate(opcodes):
            if tag != 'equal':
                # Include context lines before this change
                for j in range(max(0, i - 1), i):
                    if opcodes[j][0] == 'equal':
                        prev_alo, prev_ahi = opcodes[j][1], opcodes[j][2]
                        # Include last N lines of the previous equal block
                        context_start = max(prev_alo, prev_ahi - context_lines)
                        for line_num in range(context_start, prev_ahi):
                            included_equal_ranges.add(line_num)

                # Include context lines after this change
                for j in range(i + 1, min(len(opcodes), i + 2)):
                    if opcodes[j][0] == 'equal':
                        next_alo, next_ahi = opcodes[j][1], opcodes[j][2]
                        # Include first N lines of the next equal block
                        context_end = min(next_ahi, next_alo + context_lines)
                        for line_num in range(next_alo, context_end):
                            included_equal_ranges.add(line_num)

    paired_chars_budget = WORD_DIFF_MAX_PAIRED_CHARS

    # Remember! gmail, outlook etc dont support <style> must be inline.
    # Gmail: strips <ins> and <del> tags entirely.
    for tag, alo, ahi, blo, bhi in cruncher.get_opcodes():
        if tag == 'equal':
            if include_equal:
                yield before[alo:ahi]
            elif context_lines > 0:
                # Only include equal lines that are in the context range
                context_lines_to_include = [before[i] for i in range(alo, ahi) if i in included_equal_ranges]
                if context_lines_to_include:
                    yield context_lines_to_include
        elif include_removed and tag == 'delete':
            if include_change_type_prefix:
                yield [f'{REMOVED_PLACEMARKER_OPEN}{line}{REMOVED_PLACEMARKER_CLOSED}' for line in same_slicer(before, alo, ahi)]
            else:
                yield same_slicer(before, alo, ahi)
        elif include_replaced and tag == 'replace':
            before_lines = same_slicer(before, alo, ahi)
            after_lines = same_slicer(after, blo, bhi)

            # With word_diff, a block with the same number of lines on both sides (one changed line, or
            # e.g. a ranked table where every row moved) is paired up in order and word-diffed line by line
            block_chars = sum(map(len, before_lines)) + sum(map(len, after_lines)) if len(before_lines) > 1 else 0
            if word_diff and len(before_lines) == len(after_lines) and block_chars <= paired_chars_budget:
                paired_chars_budget -= block_chars
                paired = []
                # Similarity keys for the whole block, computed once (whitespace always collapsed).
                before_keys = [similarity_key(line) for line in before_lines]
                after_keys = [similarity_key(line) for line in after_lines]

                def _word_diff_this_pair(i: int) -> bool:
                    """Whether before_lines[i] / after_lines[i] are the same line changed in place
                    (word-diff them) rather than two different rows that landed across from each
                    other because a block was reordered (keep the block view)."""
                    if len(before_lines) == 1:
                        return True  # a single replaced line is always word-diffed, as before
                    own = normalized_similarity(before_keys[i], after_keys[i])
                    if own < WORD_DIFF_MIN_LINE_SIMILARITY:
                        return False  # unrelated
                    if own >= WORD_DIFF_SAME_LINE_SIMILARITY:
                        return True   # clearly the same line
                    # Ambiguous: if either side has a better partner nearby, this is a moved row.
                    lo = max(0, i - WORD_DIFF_MOVE_SCAN_WINDOW)
                    hi = min(len(before_lines), i + WORD_DIFF_MOVE_SCAN_WINDOW + 1)
                    for j in range(lo, hi):
                        if j == i:
                            continue
                        if normalized_similarity(before_keys[i], after_keys[j]) > own:
                            return False
                        if normalized_similarity(after_keys[i], before_keys[j]) > own:
                            return False
                    return True

                # Consecutive pairs that don't resemble each other, kept in the old-lines-then-new-lines view
                unrelated_before = []
                unrelated_after = []
                for i, (before_line, after_line) in enumerate(zip(before_lines, after_lines)):
                    compare_before_line = prepare_line(before_line)
                    compare_after_line = prepare_line(after_line)
                    if compare_before_line != compare_after_line and not _word_diff_this_pair(i):
                        unrelated_before.append(before_line)
                        unrelated_after.append(after_line)
                        continue
                    paired.extend(_line_level_replace(unrelated_before, unrelated_after, include_change_type_prefix))
                    unrelated_before, unrelated_after = [], []
                    # The matcher can leave identical lines (often blank ones) inside a replace block
                    if compare_before_line == compare_after_line:
                        paired.append(after_line)
                        continue
                    inline_diff, has_changes = render_inline_word_diff(before_line, after_line, ignore_junk=ignore_junk, tokenizer=tokenizer, include_change_type_prefix=include_change_type_prefix)
                    # Skip pairs with no real changes (only whitespace when ignore_junk is enabled)
                    if ignore_junk and not has_changes:
                        continue
                    paired.append(inline_diff)
                paired.extend(_line_level_replace(unrelated_before, unrelated_after, include_change_type_prefix))
                if paired:
                    yield paired
            else:
                # Fall back to line-level diff for multi-line changes
                yield _line_level_replace(before_lines, after_lines, include_change_type_prefix)
        elif include_added and tag == 'insert':
            if include_change_type_prefix:
                yield [f'{ADDED_PLACEMARKER_OPEN}{line}{ADDED_PLACEMARKER_CLOSED}' for line in same_slicer(after, blo, bhi)]
            else:
                yield same_slicer(after, blo, bhi)

def render_diff(
    previous_version_file_contents: str,
    newest_version_file_contents: str,
    include_equal: bool = False,
    include_removed: bool = True,
    include_added: bool = True,
    include_replaced: bool = True,
    include_change_type_prefix: bool = True,
    patch_format: bool = False,
    word_diff: bool = True,
    context_lines: int = 0,
    case_insensitive: bool = False,
    ignore_junk: bool = False,
    tokenizer: str = 'words_and_html'
) -> str:
    """
    Render the difference between two file contents.

    Args:
        previous_version_file_contents (str): Original file contents
        newest_version_file_contents (str): Modified file contents
        include_equal (bool): Include unchanged parts
        include_removed (bool): Include removed parts
        include_added (bool): Include added parts
        include_replaced (bool): Include replaced parts
        include_change_type_prefix (bool): Add prefixes to indicate change types
        patch_format (bool): Use patch format for output
        word_diff (bool): Use word-level diffing for replaced lines (controls inline rendering)
        context_lines (int): Number of unchanged lines to show around changes (like grep -C)
        case_insensitive (bool): Perform case-insensitive comparison, By default the test_json_diff/process.py is case sensitive, so this follows same logic
        ignore_junk (bool): Ignore whitespace-only changes
        tokenizer (str): Name of tokenizer to use from TOKENIZERS registry (default: 'words_and_html')

    Returns:
        str: Rendered difference
    """
    newest_lines = [line.rstrip() for line in (newest_version_file_contents or '').splitlines()]
    previous_lines = [line.rstrip() for line in (previous_version_file_contents or '').splitlines()]
    now = time.time()
    logger.debug(
        f"diff options: "
        f"include_equal={include_equal}, "
        f"include_removed={include_removed}, "
        f"include_added={include_added}, "
        f"include_replaced={include_replaced}, "
        f"include_change_type_prefix={include_change_type_prefix}, "
        f"patch_format={patch_format}, "
        f"word_diff={word_diff}, "
        f"context_lines={context_lines}, "
        f"case_insensitive={case_insensitive}, "
        f"ignore_junk={ignore_junk}, "
        f"tokenizer={tokenizer}"
    )
    if patch_format:
        patch = difflib.unified_diff(previous_lines, newest_lines)
        return "\n".join(patch)

    rendered_diff = customSequenceMatcher(
        before=previous_lines,
        after=newest_lines,
        include_equal=include_equal,
        include_removed=include_removed,
        include_added=include_added,
        include_replaced=include_replaced,
        include_change_type_prefix=include_change_type_prefix,
        word_diff=word_diff,
        context_lines=context_lines,
        case_insensitive=case_insensitive,
        ignore_junk=ignore_junk,
        tokenizer=tokenizer
    )

    def flatten(lst: List[Union[str, List[str]]]) -> str:
        result = []
        for x in lst:
            if isinstance(x, list):
                result.extend(x)
            else:
                result.append(x)
        return "\n".join(result)

    logger.debug(f"Diff generated in {time.time() - now:.2f}s")

    return flatten(rendered_diff)


# Export main public API
__all__ = [
    'render_diff',
    'customSequenceMatcher',
    'render_inline_word_diff',
    'render_nested_line_diff',
    'TOKENIZERS',
    'REMOVED_STYLE',
    'ADDED_STYLE',
    'REMOVED_INNER_STYLE',
    'ADDED_INNER_STYLE',
]
