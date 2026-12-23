# Help Me.

A help button that is always visible on the Windows computer of someone you care about. They click it, you get a
notification, you see their screen and you help them, from your browser or your phone.

![The helper's dashboard](docs/dashboard.png)

What Help Me does:

- **One-click help requests**, with a screenshot and the state of the computer.
- **Remote control with voice.** Nothing happens until the person agrees, and they can stop everything at any time.
- **Messages** in large print, with voice messages and read-aloud.
- **Scam shield**: fake security alerts, unknown remote-control software.
- **One-click repairs**: frozen program, printer, disk space.
- **Several helpers** per computer, with notifications on your device, by email or on Discord.
- **Six languages**: English, French, Spanish, German, Italian, Portuguese.

Help Me has two parts: a **server** that you host, and a **Windows program** for the other person's computer.

## What you need

| For | You need |
|---|---|
| The server | A machine that is always on, with [Docker](https://docs.docker.com/get-started/get-docker/) |
| Access from the Internet | A domain name that points to that machine |
| Building the Windows program | A Windows 10 or 11 PC, once per version (the tools take a few GB) |

The server address is written into the Windows program: this is why everyone builds their own.

## 1. Start the server

On the machine that will host Help Me:

```sh
git clone https://github.com/rob21runner/helpme.git
cd helpme
docker compose up -d --build
```

There is nothing to configure.

## 2. Give it an https address

The server only listens on the machine itself, on port 8000. It needs an HTTPS proxy in front of it. The simplest one is
[Caddy](https://caddyserver.com/docs/install), which gets the certificate by itself. Its `Caddyfile`:

```
help.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Then open `https://help.example.com`: a page lets you create the first account, which is the administrator. It asks for a
code, written in the server log on the line that starts with « Premier démarrage »:

```sh
docker compose logs app
```

Create this account from the final address: Help Me remembers it for invitation links and notifications.

## 3. Build the Windows program

On a Windows PC, install the tools (only once):

```powershell
winget install Git.Git OpenJS.NodeJS.LTS Rustlang.Rustup
```

```powershell
winget install Microsoft.VisualStudio.2022.BuildTools --override "--wait --passive --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
```

Open a **new** PowerShell window, then:

```powershell
git clone https://github.com/rob21runner/helpme.git
cd helpme
powershell -ExecutionPolicy Bypass -File scripts\build-agent.ps1 -ServerUrl https://help.example.com
```

The first build takes several minutes. The result is in `server\data\releases`.

> **Back this up.** The script creates a key in `%USERPROFILE%\.helpme\updater.key`. It signs the updates: without it,
> computers that are already set up can no longer receive any. Do not share it.

## 4. Make it available

Copy the `releases` folder to the server machine, for example:

```powershell
scp -r server\data\releases you@your-server:helpme/
```

Then, on the server, in the `helpme` folder:

```sh
docker compose cp releases app:/data/
```

## 5. Add someone's computer

In the dashboard, choose **Add a computer** and follow the steps. Run the installer on the other person's computer: it
links itself to your account.

Windows may show a blue “Windows protected your PC” screen, because the program is not signed with a paid certificate.
Choose **More info**, then **Run anyway**.

Only install Help Me with the person's consent.

## Update

On the server:

```sh
git pull
docker compose up -d --build
```

For the Windows program, repeat steps 3 and 4 after a `git pull`. Computers that are already set up update themselves
within six hours, and never while you are helping.

## Try it on your own PC, without a domain

With Docker Desktop, skip step 2: the dashboard is at <http://127.0.0.1:8000>. Build the program with
`-ServerUrl http://127.0.0.1:8000`, then add it with `docker compose cp server/data/releases app:/data/`. It will only
work on that PC.

## Going further

- [All settings](docs/settings.md): email, helping from a phone on 4G, AI pre-diagnosis, PostgreSQL, backups, changing the
  address.
- [Notifications](docs/notifications.md): email, Discord.
- [How it works](docs/how-it-works.md): security, remote control, updates, translations.

## License

Help Me is **source-available**, under the [PolyForm Noncommercial 1.0.0](LICENSE.md) license.

- **You may** use it, change it and host it for your family and friends, a charity or personal use.
- **You may not** sell it, offer it as a paid service or use it in a commercial activity without the author's written
  permission. To ask for it, open an [issue on GitHub](https://github.com/rob21runner/helpme/issues).
- **Keep** the license file and its “Required Notice” line in every copy.

The Help Me name, the lifebuoy logo and the Robfont typeface remain the property of their author. They are provided to run
Help Me, not for another product.

The code contains discreet marks of origin. They send nothing and change nothing in use: they only make it possible to
recognize Help Me when it is used outside this license.
