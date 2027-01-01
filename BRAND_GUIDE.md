# CashPulse brand guide

## Assets

The supplied logo files are in `frontend/assets/brand/`.

| Asset | Use |
| --- | --- |
| cashpulse-logo.svg | Full wordmark on light backgrounds |
| cashpulse-logo-dark.svg | Full wordmark on dark backgrounds |
| cashpulse-logo-black.svg | Single-color print on light backgrounds |
| cashpulse-logo-white.svg | Single-color print on dark backgrounds |
| cashpulse-mark.svg | Standalone mark where the name is nearby |
| cashpulse-app-icon.svg | Square application icon and favicon |
| app-icon-32.png, app-icon-180.png, app-icon-512.png | Browser and device icons |

## Colors

| Color | Hex | Use |
| --- | --- | --- |
| CashPulse teal | #0B6B66 | Primary identity and actions |
| Accent teal | #4DB6AC | Highlights |
| Ink | #14232E | Wordmark and dark text |
| White | #FFFFFF | Dark-background wordmark |

Preserve the logo aspect ratio and leave clear space around it. Use the supplied dark variant on dark backgrounds. Keep status colors distinct from brand accents.

The web app serves these files under `/assets/brand/`. New PDF and Excel reports include the application icon.

## Verification

Install `requirements-test.txt` in a local test environment. Run
`python tests/browser_review.py` with Chrome installed at the path configured
in the script. The script creates fake statements and saves screenshots under
`screenshots/verification/`. The legacy XLS fixture uses the test-only xlwt
dependency.
