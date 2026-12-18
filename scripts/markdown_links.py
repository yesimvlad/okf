"""Locate Markdown link destinations without rewriting examples or inline code."""
from dataclasses import dataclass
import re
from urllib.parse import unquote, urlsplit


def has_backslash_path(value):
    """Web paths use / on every OS; backslashes in query values are unrelated."""
    parsed = urlsplit(value)
    return '\\' in unquote(parsed.path) or '\\' in parsed.netloc

@dataclass
class Link:
    start: int
    end: int
    target: str
    outer_start: int
    outer_end: int
    label: str
    reference: bool = False


def mask_code(text):
    lines = text.splitlines(keepends=True)
    result, fence = [], None
    for line in lines:
        match = re.match(r'^ {0,3}(`{3,}|~{3,})', line)
        if fence:
            result.append(re.sub(r'[^\n]', ' ', line))
            if match and match[1][0] == fence[0] and len(match[1]) >= fence[1] and not line[match.end():].strip():
                fence = None
        elif match:
            fence = (match[1][0], len(match[1]))
            result.append(re.sub(r'[^\n]', ' ', line))
        elif line.startswith(('    ', '\t')):
            result.append(re.sub(r'[^\n]', ' ', line))
        else:
            result.append(line)
    masked = ''.join(result)
    # Match the exact delimiter length; embedded single ticks may occur in double-tick spans.
    pattern = r'(?<!`)(`+)(?!`)([\s\S]*?)(?<!`)\1(?!`)'
    return re.sub(pattern, lambda m: re.sub(r'[^\n]', ' ', m[0]), masked)


def destinations(text):
    masked = mask_code(text)
    links = []
    for match in re.finditer(r'^ {0,3}\[([^\]^\n][^\]\n]*)\]:[ \t]*(?:\n[ \t]+)?(<[^>\n]+>|[^\s]+)[^\n]*', masked, re.M):
        start, end = match.span(2)
        if masked[start] == '<':
            start += 1; end -= 1
        links.append(Link(start, end, text[start:end], match.start(), match.end(), match[1], True))
    for match in re.finditer(r'\]\(', masked):
        start = match.end()
        while start < len(text) and text[start] in ' \t\n':
            start += 1
        angle = start < len(text) and text[start] == '<'
        if angle:
            begin = start + 1; end = masked.find('>', begin)
            if end < 0: continue
        else:
            begin = start; end = start; level = 0
            while end < len(text):
                char = masked[end]
                if char == '\\': end += 2; continue
                if char == '(':
                    level += 1
                elif char == ')':
                    if level == 0: break
                    level -= 1
                elif char.isspace() and level == 0: break
                end += 1
        # Optional title follows the destination; locate the enclosing close delimiter.
        close = end + 1 if angle else end
        quote = None
        while close < len(text):
            char = masked[close]
            if quote:
                if char == quote: quote = None
            elif char in '\"\'': quote = char
            elif char == ')': break
            close += 1
        label_start = masked.rfind('[', 0, match.start())
        if close >= len(text) or label_start < 0: continue
        if label_start and masked[label_start - 1] == '!': label_start -= 1
        label = text[label_start:match.start()].lstrip('![')
        links.append(Link(begin, end, text[begin:end], label_start, close + 1, label))
    return sorted(links, key=lambda x: x.start)


def rewrite(text, transform):
    edits = []
    for link in destinations(text):
        target = transform(link.target)
        if target == link.target: continue
        if target is not None:
            edits.append((link.start, link.end, target))
        elif not link.reference:
            edits.append((link.outer_start, link.outer_end, link.label))
        else:
            edits.append((link.outer_start, link.outer_end, ''))
            label = re.escape(link.label)
            masked = mask_code(text)
            pattern = rf'\[([^\]\n]+)\]\[\s*{label}\s*\]|\[({label})\](?:\[\])?(?![:(\[])'
            for match in re.finditer(pattern, masked, re.I):
                if match.start() == link.outer_start: continue
                edits.append((match.start(), match.end(), match[1] or match[2]))
    for start, end, value in sorted(set(edits), reverse=True):
        text = text[:start] + value + text[end:]
    return text
