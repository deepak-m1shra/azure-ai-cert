# Azure AI Certification Study Guide Generator

A Python tool that scrapes Microsoft Learn learning paths and generates a structured PDF study guide for Azure AI certifications (AI-900, AI-102, or any other cert).

## Features

- Scrapes any Microsoft Learn learning path(s) automatically
- Generates a structured, paginated PDF study guide
- Caches scraped content to JSON to avoid redundant network requests
- Supports multiple learning paths in a single run
- Works for AI-900, AI-102, or any Microsoft Learn certification

## Requirements

- Python 3.8+
- Dependencies listed in `requirements.txt`

## Installation

```bash
pip install -r requirements.txt
```

## Usage

### AI-900 (Azure AI Fundamentals)

```bash
python create_study_guide.py \
    --title "AI-900 Study Guide" \
    --output ai900_study_guide.pdf \
    --paths "https://learn.microsoft.com/en-us/training/paths/introduction-to-ai-on-azure/"
```

### AI-102 (Azure AI Engineer Associate) — multiple learning paths

```bash
python create_study_guide.py \
    --title "AI-102 Study Guide" \
    --output ai102_study_guide.pdf \
    --paths \
        "https://learn.microsoft.com/en-us/training/paths/create-custom-copilots-ai-studio/" \
        "https://learn.microsoft.com/en-us/training/paths/develop-ai-agent-on-azure/"
```

### Re-run using cached content (skips network requests)

```bash
python create_study_guide.py \
    --title "AI-900 Study Guide" \
    --output ai900_study_guide.pdf \
    --cache scraped_content.json \
    --paths "https://learn.microsoft.com/en-us/training/paths/introduction-to-ai-on-azure/"
```

## Arguments

| Argument | Description |
|----------|-------------|
| `--title` | Title to display on the PDF cover page |
| `--output` | Output PDF file path |
| `--paths` | One or more Microsoft Learn learning path URLs |
| `--cache` | (Optional) Path to a cached `scraped_content.json` file to skip scraping |

## Output

- **PDF study guide** — structured document with cover page, table of contents, module content, and key concepts
- **`scraped_content.json`** — cached raw content from Microsoft Learn (reuse with `--cache` to avoid re-scraping)

## Notes

- The scraper respects a 1.5-second delay between requests to avoid rate limiting
- A Microsoft Learn module catalog is fetched at startup to resolve module URLs
- Characters not supported in PDF latin-1 encoding are safely normalized
