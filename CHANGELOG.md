# Changelog

## [2.3.0] - 2027-01-02

### Statement imports

- Prompt for passwords when encrypted PDF, XLSX, or XLS statements require one.
- Keep decrypted content in memory and limit repeated incorrect password attempts.
- Correct debit sign and day-first date handling for bank statements.
- Extract multiline statements using column positions and warn about inconsistent running balances.
- Preview password-protected statements before saving transactions.

### Reports and interface

- Share financial calculations and report figures across the API, PDF, and Excel exports.
- Add CashPulse brand assets, device icons, and a brand guide.
- Handle recurring obligations with the same estimated due date in liquidity reports.
- Add synthetic report examples and browser verification screenshots.

### Verification

- Validate release imports and saved model predictions during Render builds and GitHub Actions checks.
- Run API and report tests on pull requests and pushes to main.
- Check model availability alongside scheduled Render health checks.

- Add API, financial report, and browser tests for statement imports and report consistency.
- Pin scikit-learn to the saved model version and align runtime dependencies.
- Exclude local credentials, databases, logs, and older screenshots from Git.

## [2.2.0] - 2027-01-01

### Deployment

- Removed Vercel deployment configuration and documentation; Render is the production host.
- Added Render Blueprint settings for Supabase PostgreSQL, private Storage, and production secrets.

### Security

- Removed the hard-coded authentication signing-key fallback.
- Require production environment settings; local development generates a temporary random signing key when `CASHPULSE_SECRET` is unset.
- Added local `.env` loading while keeping secret-bearing environment files out of Git and deployment bundles.
- Added ignore rules for common private-key and credential file formats.

### Documentation

- Added a safe `.env.example` template and local configuration instructions.
- Updated the README and Render/Supabase deployment instructions.
