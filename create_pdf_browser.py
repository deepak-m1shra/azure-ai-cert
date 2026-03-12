#!/usr/bin/env python3
"""
Browser-rendered visual PDF study guide for Microsoft Learn AI-900.

Renders each unit page in Chromium headless (Playwright), capturing full
article layout including images, then merges all pages into a single PDF.

Usage:
    # Full run
    python create_pdf_browser.py --output ai900_visual_study_guide.pdf

    # Test on subset of modules (1-indexed)
    python create_pdf_browser.py --chapters 1,2 --output test.pdf --keep-temp

    # Keep temp per-unit PDFs after merge
    python create_pdf_browser.py --output guide.pdf --keep-temp
"""

import argparse
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# Dependency imports
# ---------------------------------------------------------------------------
try:
    from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout
except ImportError:
    sys.exit("playwright not installed. Run: pip install playwright")

try:
    import pypdf
except ImportError:
    sys.exit("pypdf not installed. Run: pip install pypdf")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
SCRAPED_JSON = Path(__file__).parent / "scraped_content.json"
TEMP_DIR = Path(__file__).parent / "temp_pdf_pages"

# CSS injected into every page to hide chrome UI and focus on article content
HIDE_CSS = """
    header, .header, #header,
    footer, .footer, #footer,
    nav, .nav, .navigation, #navigation,
    .sidebar, #sidebar, aside,
    .breadcrumb, .breadcrumbs,
    .feedback-section, .feedback,
    .ms-Callout, .action-container,
    .module-banner, .learning-path-banner,
    .docon, .uhf-top, #uhf-header, #uhf-footer,
    [data-bi-name="header"], [data-bi-name="footer"],
    [data-bi-name="breadcrumbs"], [data-bi-name="feedback"],
    .unit-navigation, .unit-progress,
    .achievement-section, .achievements,
    .social-share, .share-section,
    .hero, .banner,
    .visually-hidden { display: none !important; }

    body { margin: 0 !important; padding: 0 !important; }
    .content, main, article, #main-column,
    .unit-content, .module-content {
        max-width: 100% !important;
        margin: 0 auto !important;
        padding: 16px 24px !important;
    }
"""

# JavaScript run after page load: clicks "Text and images" tab, forces content visible
REVEAL_JS = """
() => {
    // Click the "Text and images" pivot tab if present
    const pivotItems = document.querySelectorAll('[role="tab"], .pivot-item, [data-tab-id]');
    for (const el of pivotItems) {
        if (el.textContent && el.textContent.trim().toLowerCase().includes('text and image')) {
            el.click();
            break;
        }
    }

    // Force text/images pivot content visible
    const textPivots = document.querySelectorAll(
        '[data-pivot="text"], [data-content="text-and-images"], .text-and-images'
    );
    for (const el of textPivots) {
        el.style.display = 'block';
        el.style.visibility = 'visible';
        el.style.opacity = '1';
    }

    // Hide video-only placeholders
    const videoPivots = document.querySelectorAll(
        '[data-pivot="video"], [data-content="video"]'
    );
    for (const el of videoPivots) {
        el.style.display = 'none';
    }
}
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_proxy(proxy_url: str) -> dict | None:
    """Parse HTTP_PROXY env var into Playwright proxy dict."""
    if not proxy_url:
        return None
    try:
        parsed = urlparse(proxy_url)
        server = f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"
        result = {"server": server}
        if parsed.username:
            result["username"] = parsed.username
        if parsed.password:
            result["password"] = parsed.password
        return result
    except Exception:
        return {"server": proxy_url}


def make_separator_pdf(title: str, module_num: int, total_modules: int) -> bytes:
    """Return raw bytes of a blue separator page PDF using reportlab or fpdf2."""
    try:
        from fpdf import FPDF

        pdf = FPDF(orientation="P", unit="mm", format="A4")
        pdf.add_page()
        pdf.set_fill_color(0, 84, 166)  # Microsoft blue
        pdf.rect(0, 0, 210, 297, "F")

        pdf.set_text_color(255, 255, 255)
        pdf.set_font("Helvetica", "B", 14)
        pdf.set_y(100)
        pdf.cell(0, 10, f"Module {module_num} of {total_modules}", align="C", new_x="LMARGIN", new_y="NEXT")

        pdf.set_font("Helvetica", "B", 22)
        pdf.set_y(120)
        # Wrap long titles
        pdf.multi_cell(0, 12, title, align="C")

        return pdf.output()
    except Exception as e:
        print(f"  Warning: could not generate separator page: {e}")
        return b""


def render_unit_pdf(page, url: str, out_path: Path) -> bool:
    """Navigate to url, inject CSS/JS, and print to PDF. Returns True on success."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=60_000)
        # Wait for main content to appear
        try:
            page.wait_for_selector("main, article, .unit-content, #main-column", timeout=15_000)
        except PWTimeout:
            pass  # proceed anyway

        # Small pause for dynamic content to settle
        time.sleep(1.5)

        # Inject CSS to hide chrome elements
        page.add_style_tag(content=HIDE_CSS)

        # Run JS to reveal text+images content
        page.evaluate(REVEAL_JS)

        # Another short pause for re-layout
        time.sleep(0.5)

        # Print to PDF (A4, landscape=False)
        pdf_bytes = page.pdf(
            format="A4",
            print_background=True,
            margin={"top": "15mm", "bottom": "15mm", "left": "15mm", "right": "15mm"},
        )

        out_path.write_bytes(pdf_bytes)
        return True

    except PWTimeout:
        print(f"  TIMEOUT: {url}")
        return False
    except Exception as e:
        print(f"  ERROR on {url}: {e}")
        return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Generate browser-rendered PDF study guide")
    parser.add_argument("--output", default="ai900_visual_study_guide.pdf",
                        help="Output PDF path (default: ai900_visual_study_guide.pdf)")
    parser.add_argument("--chapters", default="",
                        help="Comma-separated module numbers to include (1-indexed). Default: all")
    parser.add_argument("--keep-temp", action="store_true",
                        help="Keep temp per-unit PDFs after merge")
    parser.add_argument("--json", default=str(SCRAPED_JSON),
                        help=f"Path to scraped_content.json (default: {SCRAPED_JSON})")
    args = parser.parse_args()

    # Load scraped content
    json_path = Path(args.json)
    if not json_path.exists():
        sys.exit(f"scraped_content.json not found at {json_path}")

    with open(json_path) as f:
        data = json.load(f)

    # Support both list (one path) and dict formats
    if isinstance(data, list):
        all_modules = []
        for path_entry in data:
            all_modules.extend(path_entry.get("modules", []))
    else:
        all_modules = data.get("modules", [])

    total_modules = len(all_modules)
    print(f"Loaded {total_modules} modules from {json_path}")

    # Filter modules if --chapters specified
    if args.chapters:
        selected = set()
        for part in args.chapters.split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-", 1)
                selected.update(range(int(a), int(b) + 1))
            else:
                selected.add(int(part))
        modules = [(i + 1, all_modules[i]) for i in range(total_modules) if (i + 1) in selected]
        print(f"Filtering to modules: {sorted(selected)}")
    else:
        modules = [(i + 1, m) for i, m in enumerate(all_modules)]

    if not modules:
        sys.exit("No modules matched the chapter filter.")

    # Prepare temp directory
    TEMP_DIR.mkdir(exist_ok=True)

    # Parse proxy
    proxy_config = parse_proxy(os.environ.get("HTTP_PROXY", ""))
    if proxy_config:
        print(f"Using proxy: {proxy_config['server']}")

    # Collect all PDF paths in order for final merge
    ordered_pdf_paths: list[Path] = []

    with sync_playwright() as pw:
        launch_kwargs = {
            "headless": True,
            "executable_path": "/root/.cache/ms-playwright/chromium_headless_shell-1194/chrome-linux/headless_shell",
        }
        if proxy_config:
            launch_kwargs["proxy"] = proxy_config

        browser = pw.chromium.launch(**launch_kwargs)
        context = browser.new_context(
            ignore_https_errors=True,
            viewport={"width": 1280, "height": 900},
        )
        page = context.new_page()

        for mod_num, module in modules:
            mod_title = module.get("title", f"Module {mod_num}")
            units = module.get("units", [])
            print(f"\n=== Module {mod_num}/{total_modules}: {mod_title} ({len(units)} units) ===")

            # Write blue separator page
            sep_bytes = make_separator_pdf(mod_title, mod_num, total_modules)
            if sep_bytes:
                sep_path = TEMP_DIR / f"mod_{mod_num:02d}_separator.pdf"
                sep_path.write_bytes(sep_bytes)
                ordered_pdf_paths.append(sep_path)

            # Render each unit
            for unit_idx, unit in enumerate(units, 1):
                unit_title = unit.get("title", f"Unit {unit_idx}")
                unit_url = unit.get("url", "")

                if not unit_url:
                    print(f"  [{unit_idx}/{len(units)}] SKIP (no URL): {unit_title}")
                    continue

                out_path = TEMP_DIR / f"mod_{mod_num:02d}_unit_{unit_idx:02d}.pdf"

                print(f"  [{unit_idx}/{len(units)}] {unit_title}")
                print(f"           {unit_url}")

                success = render_unit_pdf(page, unit_url, out_path)
                if success:
                    ordered_pdf_paths.append(out_path)
                    print(f"           -> {out_path.name} ({out_path.stat().st_size // 1024} KB)")

        context.close()
        browser.close()

    # Merge all PDFs
    output_path = Path(args.output)
    print(f"\nMerging {len(ordered_pdf_paths)} PDF files -> {output_path}")

    writer = pypdf.PdfWriter()
    for pdf_path in ordered_pdf_paths:
        if not pdf_path.exists():
            print(f"  MISSING: {pdf_path}")
            continue
        try:
            reader = pypdf.PdfReader(str(pdf_path))
            for p in reader.pages:
                writer.add_page(p)
        except Exception as e:
            print(f"  Error merging {pdf_path.name}: {e}")

    with open(output_path, "wb") as f:
        writer.write(f)

    size_kb = output_path.stat().st_size // 1024
    print(f"Done! Output: {output_path} ({size_kb} KB, {len(writer.pages)} pages)")

    # Cleanup temp files
    if not args.keep_temp:
        shutil.rmtree(TEMP_DIR, ignore_errors=True)
        print(f"Removed temp directory: {TEMP_DIR}")
    else:
        print(f"Kept temp files in: {TEMP_DIR}")


if __name__ == "__main__":
    main()
