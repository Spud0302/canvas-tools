# canvas-tools

Python scripts I wrote against the Canvas LMS REST API to manage my RMIT coursework.
They run on my desktop and feed an Obsidian vault.

| Script                         | What it does                                                                                                                                   |
| ------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------- |
| `canvas_download.py`           | Bulk-downloads all files from enrolled courses. Falls back to scraping modules/pages/assignments when a teacher hides the Files tab (API 403). |
| `canvas_due_dates.py`          | Pulls every assignment due date and writes a sorted checklist note into the vault — tick state survives re-runs.                               |
| `canvas_pull_submissions.py`   | Archives my submitted work per course into a local submissions archive.                                                                        |
| `canvas_organise_downloads.py` | Sorts downloaded course files into the vault's per-subject folder structure, de-duplicating along the way.                                     |

## Setup

Create `canvas_config.json` next to the scripts (never commit it — it holds your API token):

```json
{
  "base_url": "https://your-instance.instructure.com",
  "api_token": "your-canvas-api-token",
  "course_ids": [12345, 67890]
}
```

Requires `requests` (`pip install requests`). Python 3.10+.
