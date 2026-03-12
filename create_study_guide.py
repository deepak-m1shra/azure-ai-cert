#!/usr/bin/env python3
"""
Microsoft Learn Azure AI Certification Study Guide Generator

Generic script to scrape any Microsoft Learn learning path(s) and generate
a structured PDF study guide. Works for AI-900, AI-102, or any other cert.

Usage:
    # AI-900
    python create_study_guide.py \
        --title "AI-900 Study Guide" \
        --output ai900_study_guide.pdf \
        --paths "https://learn.microsoft.com/en-us/training/paths/introduction-to-ai-on-azure/"

    # AI-102 (multiple learning paths)
    python create_study_guide.py \
        --title "AI-102 Study Guide" \
        --output ai102_study_guide.pdf \
        --paths \
            "https://learn.microsoft.com/en-us/training/paths/create-custom-copilots-ai-studio/" \
            "https://learn.microsoft.com/en-us/training/paths/develop-ai-agent-on-azure/"

    # Re-run using cached content (skips network requests)
    python create_study_guide.py \
        --title "AI-900 Study Guide" \
        --output ai900_study_guide.pdf \
        --cache scraped_content.json \
        --paths "https://learn.microsoft.com/en-us/training/paths/introduction-to-ai-on-azure/"
"""

import argparse
import json
import os
import re
import time
from datetime import date

import requests
from bs4 import BeautifulSoup
from fpdf import FPDF

BASE_URL = "https://learn.microsoft.com"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
REQUEST_DELAY = 1.5  # seconds between requests

# Cached catalog of modules from Microsoft Learn API (loaded once at startup)
_CATALOG_MODULES = None


def load_catalog():
    """Load Microsoft Learn module catalog (cached after first call)."""
    global _CATALOG_MODULES
    if _CATALOG_MODULES is not None:
        return _CATALOG_MODULES
    print("  Loading Microsoft Learn module catalog...")
    try:
        resp = requests.get(
            "https://learn.microsoft.com/api/catalog/?locale=en-us",
            headers={**HEADERS, "Accept": "application/json"},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        _CATALOG_MODULES = {m["uid"]: m for m in data.get("modules", [])}
        print(f"  Catalog loaded: {len(_CATALOG_MODULES)} modules")
    except Exception as e:
        print(f"  WARNING: Could not load catalog: {e}")
        _CATALOG_MODULES = {}
    return _CATALOG_MODULES


def uid_to_module_url(uid, catalog):
    """
    Convert a module UID to its canonical URL.
    Strategy:
      1. Direct catalog lookup by full UID
      2. Construct URL from UID slug, verify with HEAD request
      3. Try slug + '-azure' variant (some newer modules)
    """
    # 1. Catalog lookup
    if uid in catalog:
        url = catalog[uid]["url"].split("?")[0]
        if not url.endswith("/"):
            url += "/"
        return catalog[uid].get("title", uid.split(".")[-1]), url

    # 2. Construct from UID slug
    # UID patterns: learn.wwl.{slug}, learn.{slug}, learn.{ns}.{slug}
    parts = uid.split(".")
    slug = parts[-1] if len(parts) >= 2 else uid

    def get_title_from_module_page(url):
        """Fetch module page and extract the title from h1 or meta."""
        try:
            r = requests.get(url, headers=HEADERS, timeout=15)
            if r.status_code == 200:
                soup = BeautifulSoup(r.text, "html.parser")
                h1 = soup.find("h1")
                return h1.get_text(strip=True) if h1 else None
        except Exception:
            pass
        return None

    base = f"{BASE_URL}/en-us/training/modules/{slug}/"
    try:
        resp = requests.head(base, headers=HEADERS, timeout=10, allow_redirects=True)
        if resp.status_code == 200:
            title = get_title_from_module_page(base) or slug.replace("-", " ").title()
            return title, base
    except Exception:
        pass

    # 3. Try slug + '-azure' variant
    azure_base = f"{BASE_URL}/en-us/training/modules/{slug}-azure/"
    try:
        resp = requests.head(azure_base, headers=HEADERS, timeout=10, allow_redirects=True)
        if resp.status_code == 200:
            title = get_title_from_module_page(azure_base) or slug.replace("-", " ").title()
            return title, azure_base
    except Exception:
        pass

    print(f"  WARNING: Could not resolve URL for UID: {uid}")
    return uid, None


def safe_text(text):
    """Encode text to latin-1 safely, replacing unsupported characters."""
    if not text:
        return ""
    # Normalize common unicode characters to ASCII equivalents
    replacements = {
        "\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "--", "\u2026": "...", "\u00e2": "a",
        "\u00e9": "e", "\u00e8": "e", "\u00ea": "e", "\u00e0": "a",
        "\u2022": "*", "\u25cf": "*", "\u2192": "->", "\u2190": "<-",
        "\u00b0": " deg", "\u00b1": "+/-", "\u00d7": "x", "\u00f7": "/",
        "\u03b1": "alpha", "\u03b2": "beta", "\u03c3": "sigma",
        "\u2208": "in", "\u2260": "!=", "\u2264": "<=", "\u2265": ">=",
        "\u00ae": "(R)", "\u2122": "(TM)", "\u00a9": "(C)",
        "\u00a0": " ",  # non-breaking space
    }
    for uni, ascii_eq in replacements.items():
        text = text.replace(uni, ascii_eq)
    return text.encode("latin-1", errors="replace").decode("latin-1")


def fetch_page(url, retries=1):
    """Fetch a URL and return BeautifulSoup object, or None on failure."""
    for attempt in range(retries + 1):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            return BeautifulSoup(resp.text, "html.parser")
        except requests.RequestException as e:
            if attempt < retries:
                print(f"    Retry after error: {e}")
                time.sleep(3)
            else:
                print(f"    ERROR fetching {url}: {e}")
                return None


def get_module_urls(learning_path_url):
    """
    Discover all module URLs from a Microsoft Learn learning path page.

    Since the learning path page renders its module list via JavaScript,
    we extract module UIDs directly from the raw HTML (they're embedded
    as data attributes for the JS renderer), then resolve each UID to
    its canonical URL via the Learn catalog API.

    Returns list of (title, absolute_url) tuples in learning path order.
    """
    print(f"  Discovering modules from: {learning_path_url}")
    catalog = load_catalog()

    # Fetch the learning path page (raw HTML contains module UIDs)
    try:
        resp = requests.get(learning_path_url, headers=HEADERS, timeout=30)
        resp.raise_for_status()
        html = resp.text
    except requests.RequestException as e:
        print(f"  ERROR fetching learning path: {e}")
        return []

    # Extract module UIDs embedded in the page HTML
    # Patterns: learn.wwl.{slug}, learn.{ns}.{slug}, learn.{slug}
    # Module UIDs contain hyphens in the slug portion
    all_uids = re.findall(r'learn(?:\.[a-z][a-z0-9-]*)+', html)
    # Deduplicate while preserving order, keep only module UIDs (not LP or trophy UIDs)
    seen = set()
    module_uids = []
    for uid in all_uids:
        parts = uid.split(".")
        if uid in seen:
            continue
        # Module UIDs: last segment is a hyphenated slug (e.g. get-started-ai-fundamentals)
        slug = parts[-1]
        # Module UIDs have 3+ parts: learn.{ns}.{slug} (LP UIDs have only 2)
        if len(slug) > 5 and "-" in slug and len(parts) >= 3:
            # Skip known non-module UIDs (learning path, trophy, unit patterns)
            if not any(x in uid for x in [".trophy", ".knowledge-check", ".summary"]):
                seen.add(uid)
                module_uids.append(uid)

    print(f"  Found {len(module_uids)} module UIDs in page HTML")

    modules = []
    for uid in module_uids:
        title, url = uid_to_module_url(uid, catalog)
        if url:
            modules.append((title, url))
            time.sleep(0.3)  # small delay between HEAD requests

    time.sleep(REQUEST_DELAY)
    return modules


def get_unit_urls(module_url):
    """
    Discover all unit URLs from a Microsoft Learn module index page.
    Returns list of (title, absolute_url) tuples.
    """
    soup = fetch_page(module_url)
    if not soup:
        return []

    units = []

    # Primary selector: ul#unit-list li.module-unit a.unit-title
    unit_list = soup.find("ul", id="unit-list")
    if unit_list:
        for a in unit_list.find_all("a", class_="unit-title"):
            href = a.get("href", "")
            title = a.get_text(strip=True)
            if href and title:
                if href.startswith("http"):
                    abs_url = href
                elif href.startswith("/"):
                    abs_url = BASE_URL + href
                else:
                    # Relative to module URL
                    abs_url = module_url.rstrip("/") + "/" + href.lstrip("/")
                units.append((title, abs_url))

    # Fallback: any links with /training/modules/{slug}/{unit} pattern
    if not units:
        module_slug = module_url.rstrip("/").split("/")[-1]
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if f"/training/modules/{module_slug}/" in href:
                abs_url = BASE_URL + href if href.startswith("/") else href
                title = a.get_text(strip=True)
                if title and abs_url not in [u[1] for u in units]:
                    units.append((title, abs_url))

    time.sleep(REQUEST_DELAY)
    return units


def parse_content_elements(container):
    """
    Parse HTML elements from a content container into structured blocks.
    Returns list of {"type": str, "text": str, "items": list} dicts.
    """
    blocks = []
    if not container:
        return blocks

    for elem in container.children:
        if not hasattr(elem, "name") or elem.name is None:
            # Text node
            text = elem.strip() if isinstance(elem, str) else ""
            if text:
                blocks.append({"type": "p", "text": text})
            continue

        tag = elem.name.lower()

        if tag in ("h1", "h2"):
            text = elem.get_text(strip=True)
            if text:
                blocks.append({"type": "h2", "text": text})

        elif tag == "h3":
            text = elem.get_text(strip=True)
            if text:
                blocks.append({"type": "h3", "text": text})

        elif tag in ("h4", "h5", "h6"):
            text = elem.get_text(strip=True)
            if text:
                blocks.append({"type": "h4", "text": text})

        elif tag == "p":
            text = elem.get_text(strip=True)
            if text:
                blocks.append({"type": "p", "text": text})

        elif tag in ("ul", "ol"):
            items = []
            for li in elem.find_all("li", recursive=False):
                item_text = li.get_text(separator=" ", strip=True)
                if item_text:
                    items.append(item_text)
            if items:
                blocks.append({"type": "ul", "items": items})

        elif tag == "table":
            # Convert table to text rows
            rows = []
            for tr in elem.find_all("tr"):
                cells = [td.get_text(strip=True) for td in tr.find_all(["td", "th"])]
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append({"type": "table", "rows": rows})

        elif tag == "div":
            classes = elem.get("class", [])
            class_str = " ".join(classes).lower()

            if "note" in class_str or "warning" in class_str or "tip" in class_str or "important" in class_str:
                text = elem.get_text(separator=" ", strip=True)
                if text:
                    note_type = "NOTE"
                    if "warning" in class_str:
                        note_type = "WARNING"
                    elif "tip" in class_str:
                        note_type = "TIP"
                    elif "important" in class_str:
                        note_type = "IMPORTANT"
                    blocks.append({"type": "note", "label": note_type, "text": text})
            else:
                # Recurse into generic divs
                inner = parse_content_elements(elem)
                blocks.extend(inner)

        elif tag in ("section", "article"):
            inner = parse_content_elements(elem)
            blocks.extend(inner)

        elif tag == "pre":
            code = elem.get_text()
            if code.strip():
                blocks.append({"type": "code", "text": code.strip()})

        elif tag == "blockquote":
            text = elem.get_text(separator=" ", strip=True)
            if text:
                blocks.append({"type": "quote", "text": text})

    return blocks


def fetch_unit_content(unit_url):
    """
    Fetch a unit page and extract the 'Text and images' tab content.
    Returns dict with 'title' and 'blocks' (list of content blocks).
    """
    soup = fetch_page(unit_url)
    if not soup:
        return {"title": "Error loading page", "blocks": [], "url": unit_url}

    # Extract unit title
    title_elem = (
        soup.find("h1", id="module-unit-title")
        or soup.find("h1", class_=lambda c: c and "title" in c)
        or soup.find("h1")
    )
    title = title_elem.get_text(strip=True) if title_elem else "Untitled Unit"

    # CRITICAL: Select only the "Text and images" tab content
    # data-pivot="text" is the Text & Images tab
    # data-pivot="video" is the Video tab — always skip this
    text_zone = soup.find("div", attrs={"data-pivot": "text"})

    blocks = []
    if text_zone:
        blocks = parse_content_elements(text_zone)
    else:
        # Fallback: try main content container
        content_div = (
            soup.find("div", id="module-unit-content")
            or soup.find("main", id="main")
            or soup.find("article")
        )
        if content_div:
            # Remove video zones if present
            for video_zone in content_div.find_all("div", attrs={"data-pivot": "video"}):
                video_zone.decompose()
            blocks = parse_content_elements(content_div)

    if not blocks:
        blocks = [{"type": "p", "text": "[Video content or interactive lab — visit online for this unit]"}]

    time.sleep(REQUEST_DELAY)
    return {"title": title, "blocks": blocks, "url": unit_url}


def scrape_all(learning_path_urls):
    """
    Scrape all content from the given learning path URLs.
    Returns structured data: list of learning paths, each with modules and units.
    """
    all_paths = []

    for path_url in learning_path_urls:
        print(f"\nLearning path: {path_url}")
        modules = get_module_urls(path_url)

        if not modules:
            print(f"  WARNING: No modules found for {path_url}")
            continue

        print(f"  Found {len(modules)} modules")
        path_data = {"url": path_url, "modules": []}

        for m_idx, (module_title, module_url) in enumerate(modules, 1):
            print(f"  [{m_idx}/{len(modules)}] Module: {module_title}")
            units = get_unit_urls(module_url)

            if not units:
                print(f"    WARNING: No units found for {module_url}")
                units_data = []
            else:
                print(f"    Found {len(units)} units")
                units_data = []
                for u_idx, (unit_title, unit_url) in enumerate(units, 1):
                    print(f"    [{u_idx}/{len(units)}] Unit: {unit_title}")
                    unit_content = fetch_unit_content(unit_url)
                    units_data.append(unit_content)

            path_data["modules"].append({
                "title": module_title,
                "url": module_url,
                "units": units_data,
            })

        all_paths.append(path_data)

    return all_paths


class StudyGuidePDF(FPDF):
    """Custom PDF class with header/footer."""

    def __init__(self, title):
        super().__init__(orientation="P", unit="mm", format="A4")
        self.guide_title = title
        self.set_margins(20, 20, 20)
        self.set_auto_page_break(auto=True, margin=20)

    def header(self):
        if self.page_no() > 2:  # Skip cover and TOC pages
            self.set_font("Helvetica", "I", 8)
            self.set_text_color(128, 128, 128)
            self.cell(0, 5, safe_text(self.guide_title), align="L")
            self.ln(3)
            self.set_draw_color(200, 200, 200)
            self.line(20, self.get_y(), 190, self.get_y())
            self.ln(3)
            self.set_text_color(0, 0, 0)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", "I", 8)
        self.set_text_color(128, 128, 128)
        self.cell(0, 10, f"Page {self.page_no()}", align="C")
        self.set_text_color(0, 0, 0)


def add_cover_page(pdf, title, learning_path_urls):
    """Add a styled cover page."""
    pdf.add_page()

    # Top accent bar
    pdf.set_fill_color(0, 114, 197)  # Microsoft blue
    pdf.rect(0, 0, 210, 45, style="F")

    # Title
    pdf.set_y(55)
    pdf.set_font("Helvetica", "B", 28)
    pdf.set_text_color(0, 114, 197)
    pdf.multi_cell(0, 12, safe_text(title), align="C")

    pdf.ln(5)
    pdf.set_font("Helvetica", "", 14)
    pdf.set_text_color(80, 80, 80)
    today = date.today().strftime("%B %d, %Y")
    pdf.cell(0, 8, safe_text(f"Generated from Microsoft Learn -- {today}"), align="C")

    pdf.ln(15)
    pdf.set_draw_color(0, 114, 197)
    pdf.set_line_width(0.5)
    pdf.line(30, pdf.get_y(), 180, pdf.get_y())
    pdf.ln(10)

    # Source paths
    pdf.set_font("Helvetica", "B", 11)
    pdf.set_text_color(50, 50, 50)
    pdf.cell(0, 7, "Source Learning Paths:", align="C")
    pdf.ln(8)

    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(100, 100, 100)
    for url in learning_path_urls:
        pdf.multi_cell(0, 5, safe_text(url), align="C")
        pdf.ln(2)

    # Bottom note
    pdf.set_y(-40)
    pdf.set_font("Helvetica", "I", 9)
    pdf.set_text_color(150, 150, 150)
    pdf.multi_cell(0, 5,
        "Study guide generated for exam preparation. "
        "Content sourced from official Microsoft Learn documentation.",
        align="C")

    pdf.set_text_color(0, 0, 0)


def add_toc(pdf, toc_entries):
    """Add a table of contents page."""
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 20)
    pdf.set_text_color(0, 114, 197)
    pdf.cell(0, 12, "Table of Contents", ln=True)
    pdf.ln(3)
    pdf.set_draw_color(0, 114, 197)
    pdf.line(20, pdf.get_y(), 190, pdf.get_y())
    pdf.ln(6)

    pdf.set_text_color(0, 0, 0)

    chapter_num = 0
    for entry in toc_entries:
        if entry["type"] == "path_header":
            pdf.ln(4)
            pdf.set_font("Helvetica", "B", 11)
            pdf.set_text_color(0, 114, 197)
            pdf.cell(0, 6, safe_text(f"Learning Path: {entry['title']}"), ln=True)
            pdf.set_text_color(0, 0, 0)
        elif entry["type"] == "module":
            chapter_num += 1
            pdf.set_font("Helvetica", "B", 10)
            title_text = safe_text(f"Chapter {chapter_num}: {entry['title']}")
            # TOC entry with dots and page number placeholder
            pdf.set_x(20)
            pdf.cell(155, 6, title_text, ln=False)
            pdf.set_font("Helvetica", "", 10)
            if entry.get("page"):
                pdf.cell(0, 6, str(entry["page"]), align="R", ln=True)
            else:
                pdf.ln(6)


def add_module_chapter(pdf, module, chapter_num):
    """Add a module as a chapter to the PDF."""
    pdf.add_page()

    # Chapter header bar
    lm = pdf.l_margin
    w = pdf.w - pdf.l_margin - pdf.r_margin
    pdf.set_fill_color(0, 114, 197)
    pdf.rect(0, pdf.get_y() - 5, 210, 22, style="F")
    pdf.set_font("Helvetica", "B", 14)
    pdf.set_text_color(255, 255, 255)
    pdf.set_x(lm)
    pdf.cell(w, 8, safe_text(f"Chapter {chapter_num}"))
    pdf.ln(8)
    pdf.set_x(lm)
    pdf.set_font("Helvetica", "B", 11)
    pdf.multi_cell(w, 6, safe_text(module["title"]))
    pdf.set_text_color(0, 0, 0)
    pdf.set_x(lm)
    pdf.ln(6)

    for unit in module.get("units", []):
        add_unit_section(pdf, unit)


def add_unit_section(pdf, unit):
    """Add a unit's content as a section within a chapter."""
    title = unit.get("title", "Untitled")
    blocks = unit.get("blocks", [])

    lm = pdf.l_margin  # left margin reference

    # Unit heading
    pdf.set_font("Helvetica", "B", 12)
    pdf.set_text_color(0, 80, 150)
    pdf.set_fill_color(230, 242, 255)
    pdf.set_x(lm)
    w = pdf.w - pdf.l_margin - pdf.r_margin
    pdf.cell(w, 7, safe_text(title), fill=True)
    pdf.ln(7)
    pdf.set_x(lm)
    pdf.set_text_color(0, 0, 0)
    pdf.ln(2)

    if not blocks:
        pdf.set_font("Helvetica", "I", 10)
        pdf.set_text_color(120, 120, 120)
        pdf.set_x(lm)
        pdf.cell(w, 6, "[No text content available]")
        pdf.ln(6)
        pdf.set_text_color(0, 0, 0)
        pdf.ln(3)
        return

    for block in blocks:
        btype = block.get("type", "p")
        pdf.set_x(lm)  # always reset X to left margin before each block

        if btype == "h2":
            pdf.ln(2)
            pdf.set_x(lm)
            pdf.set_font("Helvetica", "B", 11)
            pdf.set_text_color(30, 30, 30)
            pdf.multi_cell(w, 6, safe_text(block.get("text", "")))
            pdf.ln(1)
            pdf.set_text_color(0, 0, 0)

        elif btype == "h3":
            pdf.ln(1)
            pdf.set_x(lm)
            pdf.set_font("Helvetica", "B", 10)
            pdf.multi_cell(w, 6, safe_text(block.get("text", "")))
            pdf.ln(1)

        elif btype == "h4":
            pdf.set_x(lm)
            pdf.set_font("Helvetica", "BI", 10)
            pdf.multi_cell(w, 5, safe_text(block.get("text", "")))

        elif btype == "p":
            pdf.set_font("Helvetica", "", 10)
            text = safe_text(block.get("text", ""))
            if text:
                pdf.set_x(lm)
                pdf.multi_cell(w, 5, text)
                pdf.ln(2)

        elif btype == "ul":
            pdf.set_font("Helvetica", "", 10)
            indent = 6  # mm indent for bullet
            bullet_w = 5
            text_w = w - indent - bullet_w
            for item in block.get("items", []):
                text = safe_text(item)
                if text:
                    pdf.set_x(lm + indent)
                    pdf.cell(bullet_w, 5, chr(149))  # bullet char
                    pdf.set_x(lm + indent + bullet_w)
                    pdf.multi_cell(text_w, 5, text)
                    pdf.set_x(lm)
            pdf.ln(2)

        elif btype == "note":
            label = block.get("label", "NOTE")
            text = safe_text(block.get("text", ""))
            if text:
                pdf.set_fill_color(255, 250, 220)
                pdf.set_font("Helvetica", "B", 9)
                pdf.set_x(lm + 2)
                pdf.cell(w - 2, 5, f"[{label}]", fill=True)
                pdf.ln(5)
                pdf.set_font("Helvetica", "I", 9)
                pdf.set_x(lm + 4)
                pdf.multi_cell(w - 4, 5, text)
                pdf.set_fill_color(255, 255, 255)
                pdf.set_x(lm)
                pdf.ln(2)

        elif btype == "table":
            pdf.set_font("Helvetica", "", 9)
            for row in block.get("rows", []):
                pdf.set_x(lm + 2)
                pdf.multi_cell(w - 2, 5, safe_text(row))
                pdf.set_x(lm)
            pdf.ln(2)

        elif btype == "code":
            pdf.set_font("Courier", "", 8)
            pdf.set_fill_color(245, 245, 245)
            code_text = safe_text(block.get("text", ""))
            for line in code_text.split("\n"):
                pdf.set_x(lm + 2)
                # Truncate very long code lines
                if len(line) > 100:
                    line = line[:97] + "..."
                pdf.cell(w - 2, 4, line, fill=True)
                pdf.ln(4)
                pdf.set_x(lm)
            pdf.set_fill_color(255, 255, 255)
            pdf.set_x(lm)
            pdf.ln(2)

        elif btype == "quote":
            pdf.set_font("Helvetica", "I", 10)
            pdf.set_x(lm + 6)
            pdf.multi_cell(w - 6, 5, safe_text(block.get("text", "")))
            pdf.set_x(lm)
            pdf.ln(2)

    pdf.set_x(lm)
    pdf.ln(4)


def build_pdf(all_paths, title, output_path):
    """Build the PDF from scraped content."""
    pdf = StudyGuidePDF(title)

    # Collect all learning path URLs for cover page
    path_urls = [p["url"] for p in all_paths]

    # Cover page
    add_cover_page(pdf, title, path_urls)

    # Gather TOC entries (we'll add TOC after, but fpdf2 doesn't support
    # deferred page numbers natively, so we do a two-pass approach:
    # first collect chapter order, then add TOC as best-effort)
    toc_entries = []
    chapter_modules = []

    for path_data in all_paths:
        if len(all_paths) > 1:
            toc_entries.append({
                "type": "path_header",
                "title": path_data["url"].split("/paths/")[-1].strip("/")
            })
        for module in path_data["modules"]:
            toc_entries.append({
                "type": "module",
                "title": module["title"],
                "page": None,
            })
            chapter_modules.append(module)

    # TOC placeholder page
    add_toc(pdf, toc_entries)

    # Content pages
    chapter_num = 0
    for path_data in all_paths:
        for module in path_data["modules"]:
            chapter_num += 1
            print(f"  Building PDF chapter {chapter_num}: {module['title']}")
            add_module_chapter(pdf, module, chapter_num)

    pdf.output(output_path)
    print(f"\nPDF saved: {output_path} ({pdf.page} pages)")


def main():
    parser = argparse.ArgumentParser(
        description="Generate a PDF study guide from Microsoft Learn learning paths."
    )
    parser.add_argument(
        "--title",
        default="Azure AI Study Guide",
        help="Title for the PDF cover page (default: 'Azure AI Study Guide')",
    )
    parser.add_argument(
        "--output",
        default="study_guide.pdf",
        help="Output PDF filename (default: study_guide.pdf)",
    )
    parser.add_argument(
        "--paths",
        nargs="+",
        required=True,
        metavar="URL",
        help="One or more Microsoft Learn learning path URLs",
    )
    parser.add_argument(
        "--cache",
        default="scraped_content.json",
        help="JSON cache file path (default: scraped_content.json). "
             "If the file exists, skips scraping and uses cached data.",
    )
    args = parser.parse_args()

    # Load from cache or scrape
    if os.path.exists(args.cache):
        print(f"Loading cached content from: {args.cache}")
        with open(args.cache, "r", encoding="utf-8") as f:
            all_paths = json.load(f)
        print(f"Loaded {len(all_paths)} learning path(s) from cache")
    else:
        print(f"Scraping {len(args.paths)} learning path(s)...")
        all_paths = scrape_all(args.paths)

        # Save cache
        with open(args.cache, "w", encoding="utf-8") as f:
            json.dump(all_paths, f, ensure_ascii=False, indent=2)
        print(f"\nCache saved: {args.cache}")

    # Build PDF
    print(f"\nBuilding PDF: {args.output}")
    build_pdf(all_paths, args.title, args.output)


if __name__ == "__main__":
    main()
