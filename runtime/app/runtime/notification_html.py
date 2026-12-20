"""Parse explicitly formatted notices into text and inert formatting instructions."""
from html.parser import HTMLParser
from urllib.parse import urlsplit

from .config import require

BLOCKS = set("p div h1 h2 h3 h4 ul ol li pre blockquote table thead tbody tr".split())
TAGS = BLOCKS | set("b strong i em u s del code kbd mark small a th td".split())
HIDDEN = {"script", "style", "iframe", "object", "svg", "math", "template", "head"}


def link_target(value):
    if not value or any(c.isspace() or ord(c) < 32 or c == "\\" for c in value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme in ("https", "http") and url.hostname and url.username is None:
            return value
    except ValueError:
        pass
    return None


class NoticeHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.text = []
        self.stack = []
        self.hidden = None

    def newline(self):
        if self.text and not self.text[-1].endswith("\n"):
            self.text.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            self.text.append(data)

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in HIDDEN:
            self.hidden = tag
        elif tag in ("br", "hr"):
            self.parts.append({"tag": tag})
            self.newline()
        elif tag in TAGS:
            if tag in BLOCKS:
                self.newline()
            if tag == "li":
                self.text.append("• ")
            part = {"tag": tag}
            if tag == "a":
                target = link_target(dict(attrs).get("href"))
                if target:
                    part["href"] = target
            self.parts.append(part)
            self.stack.append(part)

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
            return
        if not any(item["tag"] == tag for item in self.stack):
            return
        while self.stack:
            item = self.stack.pop()
            self.parts.append({"end": item["tag"]})
            if "href" in item:
                self.text.append(" (" + item["href"] + ")")
            if item["tag"] in BLOCKS:
                self.newline()
            elif item["tag"] in ("td", "th"):
                self.text.append("\t")
            if item["tag"] == tag:
                break


def parse_html(value):
    parser = NoticeHTML()
    try:
        parser.feed(value)
        parser.close()
    except (ValueError, AssertionError) as exc:
        raise ValueError("Invalid notification HTML") from exc
    parser.hidden = None
    while parser.stack:
        parser.handle_endtag(parser.stack[-1]["tag"])
    require(any(isinstance(part, str) and part.strip() for part in parser.parts),
            "HTML notifications require visible text")
    return dict(message="".join(parser.text).strip(), format="html", parts=parser.parts)
