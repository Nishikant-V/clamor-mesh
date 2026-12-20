# CLAMOR MESH responder portal

React + TypeScript + Vite dashboard for the CLAMOR MESH emergency network.

## Development

```bash
npm install
npm run dev
```

The portal expects the FastAPI backend at `http://127.0.0.1:8000` by default
(see `.env.example` for optional Vite port/proxy/map settings). On first load
it asks for an API bearer token; configure tokens in
`portal-end/backend/.env` (see the root `README.md`). The token is validated
with `GET /api/auth/me`, attached as `Authorization: Bearer <token>` to API and
voice-upload requests, and kept only in the current tab's session storage.
Failed authentication or a `401` clears the token and returns to the sign-in
screen.

## Build and checks

```bash
npm run build
npm run lint
npm run preview
```

## Offline map data

The map and routing data under `public/maps/` are bundled locally and
documented in `public/maps/README.md`. Local backup archives under
`map-backups/` are not part of the app build and are ignored by Git.
