# How Help Me. works

| Folder | Contents |
|---|---|
| `server/` | Server and dashboard: Python, FastAPI, HTML and JavaScript without a framework |
| `agent/` | Windows program: Rust, Tauri |
| `brand/` | Typeface, logo and sounds |
| `tools/` | Translation check |

The code comments and the server log are in French.

## Development

```powershell
cd server
$env:HELPME_SETUP_PAGE = "true"
uv run uvicorn app.main:app --port 8000
```

You need [uv](https://docs.astral.sh/uv/). The first-start code is shown in the window. Tests: `uv run pytest` in `server/`,
`cargo test --lib` in `agent/src-tauri/`.

## Security

- **Accounts**: Argon2id passwords, `HttpOnly` and `SameSite=Strict` cookie, header against forged requests, limited attempts.
- **Computers**: a single-use code, valid for 72 hours, is exchanged for a token specific to the computer. The token is kept in
  Windows Credential Manager; the server only has its hash.
- **Windows program**: HTTPS required (except on the PC itself), no secret in the program.
- **Dashboard**: strict content security policy; nothing sent by a computer is inserted as HTML.
- **Notifications**: never the text of a message or a screenshot.

## Remote control

The helper asks, the person accepts in a window, and a bar stays on screen for as long as the help lasts. Without an answer,
the request is refused after one minute.

Screen, voice, mouse and keyboard go through WebRTC, end-to-end encrypted, without passing through the server. The server only
checks that the helper has access to this computer, and keeps a record of each session.

The clipboard only carries text, and only what the helper has just copied.

## Administrator module

A Windows service (`HelpMeElevation`), installed on request and with the person's consent, passes the mouse and keyboard on to
administrator windows. Every 15 seconds, it asks the server whether an accepted session is in progress on this computer. If
not, it does nothing.

## Scam shield

The program watches for remote-control software being opened, a fake security alert in the browser, and a bank page open while
such software is running. The text of the pages is read on the computer, by Windows: no image or text leaves it, except the
suspicious sentence attached to the alert. Nothing is closed without a click from the person.

## Repairs

The list is closed, and checked by the server and then by the program: no free-form command is ever run. Each repair is
announced on screen.

## Windows program updates

Every six hours, the program asks whether a newer version exists. It only installs it if it is signed with your key. A hacked
server could therefore neither make it install something else nor go back to an older version.

The installer offered for download is kept separately, in `releases/installer/`, and does not change with each version:
Windows is less suspicious of a file it has already seen. `-NewInstaller` replaces it.

## Translations

The French text is the key: each language is a JSON file, `{"French text": "translation"}`, in
`server/app/web/assets/i18n/` and `agent/ui/i18n/`.

```sh
python tools/i18n_keys.py                 # missing texts per language
python tools/i18n_keys.py --json web de   # German keys to fill in
```

To add a language: one file on each side, then the language in `server/app/i18n.py`, `assets/i18n.js`, `agent/ui/i18n.js` and
`agent/src-tauri/src/i18n.rs`.
