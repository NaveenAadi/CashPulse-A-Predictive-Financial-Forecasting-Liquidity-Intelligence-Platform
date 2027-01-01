# Changelog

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
