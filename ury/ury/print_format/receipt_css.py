"""Restrict delivered CSS to static print formatting, including in QZ without CSP."""

import re

import tinycss2


# Functions used by static typography, geometry, colours and local font faces.
# Resource-loading functions with other syntaxes (e.g. image-set strings) are
# excluded. CSS escapes are decoded by the tokenizer before any policy check.
_STATIC_FUNCTIONS = frozenset("""
    calc min max clamp var env rgb rgba hsl hsla linear-gradient radial-gradient
    repeating-linear-gradient repeating-radial-gradient translate translatex translatey
    scale scalex scaley rotate matrix local format counter counters
    is where not has nth-child nth-last-child lang dir
""".split())


def _local_resource(value):
    value = value.strip()
    if any(ord(char) < 32 or char == "\\" for char in value) or value.startswith("//"):
        return False
    if value.lower().startswith("data:"):
        return value.lower().startswith(("data:image/", "data:font/", "data:application/font-woff"))
    return not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", value)


def _safe_value(tokens):
    for token in tokens:
        if token.type == "url":
            if not _local_resource(token.value):
                return False
        elif token.type == "function":
            if token.lower_name == "url":
                args = [arg for arg in token.arguments if arg.type not in ("whitespace", "comment")]
                if len(args) != 1 or args[0].type != "string" or not _local_resource(args[0].value):
                    return False
            elif token.lower_name not in _STATIC_FUNCTIONS or not _safe_value(token.arguments):
                return False
        elif token.type in ("error", "at-keyword", "{} block"):
            return False
        elif token.type in ("() block", "[] block") and not _safe_value(token.content):
            return False
        elif token.type == "ident" and token.lower_value in ("javascript", "vbscript", "expression"):
            return False
    return True


def receipt_declarations(css):
    declarations = tinycss2.parse_declaration_list(css, skip_comments=True)
    return tinycss2.serialize([
        item for item in declarations
        if item.type == "whitespace" or (
            item.type == "declaration" and item.lower_name not in ("behavior", "-ms-behavior", "-moz-binding")
            and _safe_value(item.value)
        )
    ])


def receipt_stylesheet(css):
    parts = []
    for rule in tinycss2.parse_rule_list(css, skip_comments=True):
        if rule.type == "whitespace":
            parts.append(rule.value)
            continue
        if rule.type not in ("qualified-rule", "at-rule") or not _safe_value(rule.prelude):
            continue
        if rule.type == "qualified-rule":
            header = tinycss2.serialize(rule.prelude)
            body = receipt_declarations(rule.content)
        elif rule.type == "at-rule" and rule.content is not None and rule.lower_at_keyword in ("media", "page", "font-face"):
            header = "@" + rule.lower_at_keyword + tinycss2.serialize(rule.prelude)
            body = receipt_stylesheet(rule.content) if rule.lower_at_keyword == "media" else receipt_declarations(rule.content)
        else:
            continue
        parts.append(header + "{" + body + "}")
    # Serialized CSS strings can contain decoded '<'. Keep them in CSS raw text.
    return "".join(parts).replace("</", r"\3c /").replace("<!--", r"\3c !--")
