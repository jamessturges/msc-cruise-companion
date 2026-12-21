# MSC Cruise Companion (Headless Read-Only CLI & Offline JSON Cache)

A zero-dependency Python 3 (3.9+) read-only CLI and offline JSON cache for querying an MSC cruise's Daily Programme, venues & opening hours, itinerary, shore excursions, theatre shows, and private check-in/cabin status — built for terminal use, personal scripts, and AI agents.

> **Disclaimer**: This is an unofficial, independent, strictly read-only personal tool. It is not affiliated with, endorsed by, or sponsored by MSC Cruises. No proprietary API keys, client secrets, or personal data are included in this repository.

## Features

- **Offline-first JSON cache**: Query schedules, venues, dining, itinerary, and shows instantaneously without hitting the network on every command.
- **Ashore & Onboard support**: Works with both **Ashore** (`https://msc4me-api.msccruises.com/api/jsonws`) and **Onboard Ship Wi-Fi** (`https://api.mscsmartship.com/api/jsonws`).
- **Local credential & session management**: Stores your booking credentials and session tokens locally in `.secrets/session.json` (`0600`) with automatic session renewal (`refresh-login` and `login-passenger-by-booking-number`).
- **Private reservation summary**: Reports assigned check-in time, explicitly available earlier check-in slots, cabin assignment/guarantee status, and cabin category strictly from private cache (`0600`), excluded from the shared export.
- **Zero dependencies**: Standard-library Python 3.9+ only on macOS, Linux, and Windows.

## Installation

Run directly from a clone with zero dependencies:

```bash
git clone https://github.com/jamessturges/msc-cruise-companion.git
cd msc-cruise-companion
python3 msc.py --help
```

Or install as a CLI tool (`msc-companion`) via `pyproject.toml`:

```bash
pipx install .
# or: uv tool install .
```

## Project Layout

- `msc.py` — Main headless CLI (`login`, `summary`, `reservation`, `schedule`, `venues`, `itinerary`, `shows`, `sync`, `status`, `config`)
- `msc_auth.py` — MSC JSON-RPC 2.0 authentication helpers (`login-system`, `login-passenger-by-booking-number`, `refresh-login`)
- `msc_client.py` — Strictly read-only MSC JSONWS API client and session manager
- `normalizer.py` — Pure normalizers for ports, milestones, daily programme, venues, theaters, excursions, and cruise metadata
- `reservation.py` — Allowlisted private reservation field extractor
- `data/cruise-export.json` — Normalized JSON dump of public cruise data (no credentials or reservation details, git-ignored)
- `data/cruise-cache.json` — Private offline cache (`0600`, git-ignored; stored under `~/.config/msc-cruise-companion` when installed as a package, or `$MSC_DATA_DIR` if set)
- `.secrets/session.json` — Local token & credential storage (`0600`, git-ignored, never emitted by CLI commands)

## Setup & Authentication

All credentials and tokens stay exclusively on your machine in `.secrets/session.json` (`0600`, inside `.secrets/` `0700`) or in environment variables.

### Option 1: Booking Credentials + Auto-Renewal (Recommended)
MSC's `POST /api/jsonws/msc.auth` JSON-RPC 2.0 endpoints (`login-passenger-by-booking-number` and `refresh-login`) require a Bearer `systemToken` (obtained via `login-system` using API client config, or provided directly).

1. Provide your API client config via environment variables (`MSC_API_KEY`, `MSC_CLIENT_ID`, `MSC_CLIENT_SECRET`) or store it once in `.secrets/session.json` (`0600`):
   ```bash
   python3 msc.py config --app-auth-stdin-json << 'EOF'
   {
     "apiKey": "...",
     "clientId": "...",
     "secret": "..."
   }
   EOF
   ```
   *(Or pipe an existing `systemToken` directly via `printf '%s' "$MSC_SYSTEM_TOKEN" | python3 msc.py config --system-token-stdin`.)*
2. Store your booking credentials and log in (prompts are hidden on a TTY; `dateOfBirth` is optional unless disambiguating passengers with the same name):
   ```bash
   python3 msc.py login
   ```
   Or non-interactively via stdin JSON (never pass credentials in CLI arguments):
   ```bash
   python3 msc.py login --stdin-json --json << 'EOF'
   {
     "bookingNumber": "YOUR_BOOKING_NUMBER",
     "firstName": "YOUR_FIRST_NAME",
     "lastName": "YOUR_LAST_NAME",
     "dateOfBirth": ""
   }
   EOF
   ```

Once configured, `python3 msc.py sync` automatically refreshes expired sessions using `refresh-login` and falls back to `login-passenger-by-booking-number` with your stored credentials.

### Option 2: Direct Session Token
If you already have a valid Bearer session token (and optional refresh token), pipe it directly via stdin:

```bash
printf '%s' "$MSC_TOKEN" | python3 msc.py config --token-stdin
```

### Capturing Your Own Client Config or Token (Proxyman / mitmproxy)

If you want to capture your own session or client config from your phone (iPhone or Android) using [Proxyman](https://proxyman.io/) or [mitmproxy](https://mitmproxy.org/):

1. Point your phone's Wi-Fi HTTP proxy at Proxyman or mitmproxy, install and trust the proxy's local root CA certificate, and launch the **MSC for Me** app.
2. Filter traffic for `msc4me-api.msccruises.com` (ashore) or `api.mscsmartship.com` (onboard).
3. **Important**: MSC's auth calls use **JSON-RPC 2.0** posted to the single-segment route **`POST /api/jsonws/msc.auth`** — the method name (`"login-system"`, `"login-passenger-by-booking-number"`, `"refresh-login"`) is inside the JSON body, not in the URL path.
4. Pick whichever you prefer:
   - **For permanent auto-renewal**: Open the `POST /api/jsonws/msc.auth` request whose JSON body has `"method": "login-system"`. Copy `<apiKey>` from the `Authorization: Basic <apiKey>` header along with `params.clientId` and `params.secret`, save them once with `python3 msc.py config --app-auth-stdin-json`, then run `python3 msc.py login`.
   - **For a quick session token**: Open any authenticated `GET /api/jsonws/msc.*` request (such as `get-daily-program`) and pipe its `Authorization: Bearer <token>` value into `python3 msc.py config --token-stdin`.
5. Turn off the proxy and avoid saving raw proxy capture files to disk once done.

## CLI Usage

Query commands read from the local offline cache instantaneously (most support `--refresh` to hit the live API first, and `--json` for structured machine-readable output):

```bash
# Authenticate interactively via hidden prompts
python3 msc.py login

# Re-authenticate using credentials already saved in .secrets/session.json
python3 msc.py login --stored --json

# Refresh full cruise data from the live MSC API (automatically renews expired sessions)
python3 msc.py sync --json

# Refresh using only existing tokens (never invoke login-system / appAuth)
python3 msc.py sync --no-system-login --json

# Voyage overview (ship, dates, themes, ports, counts)
python3 msc.py summary
python3 msc.py summary --json

# Reservation facts from the private cache (no network or session access)
python3 msc.py reservation --json

# Query daily programme (by day number, YYYY-MM-DD, port name, category, deck, venue, or search text)
python3 msc.py schedule --day 4 --category entertainment
python3 msc.py schedule --search "live music" --json
python3 msc.py schedule --day 2 --descriptions

# Query ship venues & opening hours
python3 msc.py venues --hours-only
python3 msc.py venues --category dining --json
python3 msc.py venues --deck 7 --search bar

# Itinerary & shore excursions
python3 msc.py itinerary --excursions --json
python3 msc.py itinerary --excursions --port CZM --json

# Theatre listings & scheduled theater events
python3 msc.py shows --json

# Check token/cache/endpoint status (never prints secrets)
python3 msc.py status --json

# Switch to Onboard Ship Wi-Fi mode or clear saved booking credentials
python3 msc.py config --mode onboard
python3 msc.py config --clear-credentials
```

## Example JSON Outputs (Redacted)

### `python3 msc.py summary --json`
```json
{
  "syncedAt": "2026-06-01T12:00:00+00:00",
  "mode": "ashore",
  "cruise": {
    "shipName": "MSC Example",
    "shipCode": "EX",
    "departureDate": "2026-06-01",
    "arrivalDate": "2026-06-08",
    "durationNights": 7,
    "durationDays": 8,
    "departurePort": "Miami"
  },
  "stats": {
    "daysCount": 8,
    "activitiesCount": 513,
    "venuesCount": 95,
    "portsCount": 6,
    "excursionsCount": 119,
    "theaterShowsCount": 2
  }
}
```

### `python3 msc.py reservation --json`
```json
{
  "assignedCheckInTime": {
    "status": "assigned",
    "value": "12:00",
    "source": ["cruiseData.cruiseInfo.embarkationInfo", "wciSlot.assignedSlot"]
  },
  "availableEarlierCheckInSlots": {
    "status": "no_alternatives",
    "value": [],
    "source": ["wciSlot"]
  },
  "cabinNumber": {
    "status": "guarantee_unassigned",
    "value": null,
    "source": ["myCruise"]
  },
  "cabinCategory": {
    "status": "not_exposed",
    "value": null,
    "source": null
  },
  "source": "cache",
  "fetchedAt": "2026-06-01T12:00:00+00:00"
}
```

### `python3 msc.py schedule --day 1 --limit 1 --json`
```json
{
  "count": 1,
  "activities": [
    {
      "dayKey": "20260601",
      "dateIso": "2026-06-01",
      "dayTheme": "Casual",
      "title": "Sailaway Party",
      "startHHMM": "16:00",
      "endHHMM": "17:00",
      "venue": "Pool Deck",
      "deck": "15",
      "categoryName": "Music"
    }
  ]
}
```

### `python3 msc.py status --json`
```json
{
  "settings": {
    "mode": "ashore",
    "hasUserToken": true,
    "userTokenLength": 1854,
    "userTokenExpiresAt": "2026-06-01T13:00:00+00:00",
    "hasRefreshToken": true,
    "refreshTokenExpiresAt": "2026-07-01T12:00:00+00:00",
    "hasSystemToken": true,
    "hasAppAuth": true,
    "hasBookingCredentials": true
  },
  "cacheExists": true,
  "syncedAt": "2026-06-01T12:00:00+00:00"
}
```

## Security & Read-Only Guarantees

- **Strictly read-only**: Only read-only `GET` endpoints and `POST /api/jsonws/msc.auth` (`login-system`, `login-passenger-by-booking-number`, `refresh-login`) are called. No booking modification, check-in write, cart, or purchase endpoints exist in this codebase.
- **No secret leakage**: Tokens, client config, and booking credentials stay in `.secrets/session.json` (`0600` inside `.secrets` `0700`) and are never printed to stdout/stderr or written to `data/cruise-export.json` or `data/cruise-cache.json`.
- **Private reservation separation**: `reservation --json` reads only from the private cache (`0600`). Assigned check-in time, earlier available slots, cabin number, and cabin category are excluded from `data/cruise-export.json`, and passenger travel-mate metadata is never persisted to disk.

## Reservation Details

Each field in `reservation --json` includes a `status` and `value`:
- `assigned` / `available`: Explicitly exposed by live MSC responses.
- `no_alternatives`: An explicit `availableSlots` list confirms no earlier check-in slots are available.
- `guarantee_unassigned`: An explicit guarantee/unassigned cabin indicator (such as MSC's `G00000` placeholder) is present.
- `not_exposed`: The cache lacks sufficient explicit evidence (or sources conflict). Personal-agenda embarkation milestones are never used to infer check-in assignments or availability.

## Troubleshooting & FAQ

- **`[7] @CRM: Booking not found`**: MSC's booking lookup matches your first and last name strictly against the reservation record. Try matching exact spacing/middle names from your booking confirmation.
- **Multiple guests with the same name (`Multiple passengers matched...`)**: Include `"dateOfBirth": "YYYY-MM-DD"` (and optionally `"cruiseId"`) in `--stdin-json` or at the interactive `login` prompt.
- **Why is `cabinCategory` reported as `not_exposed` on a Guarantee booking?** While MSC holds an unassigned Guarantee cabin (`G00000`), `cabinLocation` and `/msc.passengers/get-my-cabin` omit `categoryCode`. Once MSC assigns a cabin, both `cabinNumber` and `cabinCategory` populate automatically on the next `sync`.
- **Switching to Ship Wi-Fi while onboard**: Run `python3 msc.py config --mode onboard` (or `python3 msc.py sync --mode onboard`). Onboard uses `https://api.mscsmartship.com/api/jsonws`.
- **Why aren't MSC's API client keys or app-extraction helpers included in this repo?** Distributing third-party client credentials or app-decryption routines in a public repository is unnecessary and poor hygiene; users keep their own credentials and tokens strictly in local `.secrets/session.json` (`0600`) or environment variables.

## Development & Tests

Run the redacted synthetic fixture test suite (zero network calls, zero real session or cache reads):

```bash
python3 -W error -B -m unittest discover -s tests -v
```

## License

MIT — see [LICENSE](LICENSE).
