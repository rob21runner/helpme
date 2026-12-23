# Notifications for helpers

In **My account › Notifications**, each helper chooses how to be notified and for what (help requests, messages, alerts). A
notification says which computer needs them and why, with a link. It never contains the text of a message or a screenshot.

| Channel | What to set on the server |
| --- | --- |
| On the device (phone, computer) | Nothing. You need an `https://` address |
| By email, to the account's address | Email sending (`HELPME_SMTP_…`, see [settings](settings.md#email)) |
| In a Discord channel, by pasting a webhook address | Nothing |
| In a Discord channel, in one click | A Discord application (below) |
| As a Discord direct message | The same application, with its bot |

By default, an email is only sent when the dashboard is not on screen. To avoid flooding a mailbox, there are at most 3
help request emails in 10 minutes per computer, 1 for messages, and 40 emails per day and per helper.

`HELPME_DISCORD_WEBHOOK` is another, older setting: a single channel for the whole server. It suits a family, where everyone
knows each other.

## Create the Discord application

It gives the notifications the name “Help Me.” and the logo. It takes about ten minutes and is free.

1. Open <https://discord.com/developers/applications>, then **New Application**. Name: `Help Me.`
2. **General Information**: use `brand/logo/icon-512.png` as the icon, and save. The addresses of the terms (`/legal/terms`)
   and of the privacy policy (`/legal/privacy`) are optional, but reassuring.
3. **OAuth2**: under *Redirects*, add exactly `https://help.example.com/api/notifications/discord/callback` with your own
   domain, then save. Copy the *Client ID*, then create the *Client Secret* with **Reset Secret**.
4. In the `.env` file **on the server**, never in the repository:

   ```sh
   HELPME_DISCORD_CLIENT_ID=
   HELPME_DISCORD_CLIENT_SECRET=
   ```

5. Run `docker compose up -d`. The “In a Discord channel” button then appears in **My account › Notifications › Also notify me
   elsewhere**.

The person chooses the Discord server and channel on Discord. They need permission to manage webhooks on that server.

### Add direct messages

1. **Installation**: tick *User Install*. The application is added to the person's account, and to no server.
2. **Bot**: create the token with **Reset Token**, then put it in `HELPME_DISCORD_BOT_TOKEN`. None of the *Privileged Gateway
   Intents* options is needed.
3. Run `docker compose up -d`, then try it with your own account.

**Good to know.** Discord does not guarantee that a bot can write to someone who shares no server with it. Help Me therefore
sends a test right away: if Discord refuses, the person is told and the channel is not kept. Sharing a server with the bot
usually solves this.

## Security

- The address used to post in a channel is a secret. It is encrypted in the database with the `channels.key` key, stored in
  the data folder. If you lose the key, just connect Discord again.
- Access to the Discord account is only used to open the conversation, and is not kept.
- Removing a channel that was created in one click, or deleting your account, also removes the webhook from Discord.
- A computer's name can neither contain a link nor mention a whole server (`@everyone`).
