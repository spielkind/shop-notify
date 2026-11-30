# Web UI

A small web interface for the history that Shop Notify records: the state of each watched shop at a glance, the listings with their pictures (searchable and sortable by date, price, title or stock), the events of all listings with filters, the polls, the notifications waiting to be sent, and every listing with its state, price history and events. It only shows data – changing filters or settings is not part of it yet.

- **Optional:** the poller and the command line work as before without it.
- **Signed in only:** one or more accounts, managed on the server with `shop-notify-ui`.
- **No scripts:** the pages are rendered on the server and contain no JavaScript; the Content-Security-Policy forbids scripts altogether.
- **Pictures from Etsy:** the browser loads the listing pictures directly from Etsy's image servers (`i.etsystatic.com`, without a referrer) – the only other site the pages contact. The poller looks up the picture of new and changed listings; for a shop it sees for the first time, they appear within a few polls.
- **Separated:** the UI runs in its own container and reads the history through the [read-only API](api.md), which only it can reach; it never opens the poller's database. Accounts and sessions are kept in the UI's own database.
- **Version:** the footer shows the deployed version to signed-in users – also the poller's, if it differs (e.g. while only one container was updated).

## Pages

- **Overview:** a card per shop with its last poll (and how long ago it was), the last successful one, a warning if there was none for a while (the same allowance as the poller's healthcheck), the last error, the listings in the shop, the new ones of the last 7 days, the notifications waiting, the effective poll interval, Etsy's requests left for the day, and the shop's own settings from `shops.yml` (recipient tags and filters). Below, the most recent events.
- **Listings:** cards with picture, price and stock; tabs per status, a title search and the order.
- **Events:** grouped by day (Today, Yesterday, then the date – in the time zone `TZ`), filtered by event type, title, listing ID and shop.
- **Polls:** each poll with its result and changes.
- **Notifications:** per delivery group (immediate, or a [digest group](notifications.md#quiet-hours-and-recipient-digests)) how often it is sent, the next digest, the queued deliveries, failed ones (and the last failure), those held for their shop, and when the next is due; plus the listings with a notification not queued for any recipient yet. The queue is shared by all shops, so this page has no shop selection. The recipients themselves are never shown.
- **Listing:** its state, shop, times, a price history chart (a step line from the first price until now, with the lowest and highest price; also as a table for screen readers) and all its events.

### Several shops

With [several shops](multiple-shops.md), a selection "All shops / Shop A / Shop B" appears below the navigation. Choosing a shop adds `?shop=ID` to the address; the navigation, filters and further pages keep it, so a link to a page of one shop can be bookmarked. With all shops, the listings, events and polls name the shop of each item. Only the watched shops appear – the data of shops no longer watched is kept by the poller but not shown, and their listings' pages answer "not found". With a single shop, there is no selection and the pages look as before.

### Small screens

The pages need no scripts on phones either: the navigation folds into a "Menu" (an HTML `<details>` element), and tables turn into a card per row with the column names as labels.

```
Browser ──HTTPS──▶ Caddy, nginx or Apache ──▶ UI ──▶ API (read-only) ──▶ shop-notify.db
                   (TLS, Let's Encrypt)        :3000    internal network only
```

## Requirements

- Docker Compose with [`compose.yaml`](../compose.yaml) as in the [Docker guide](docker.md).
- A host name of its own for the UI, e.g. `shop.example.com`, whose DNS record points to the server. A path below another site (`example.com/shop/`) is not supported.
- Ports 80 and 443 reachable from the internet, so that Let's Encrypt can issue the certificate (port 80 is needed for it, also with your own proxy and certbot).

Choose how HTTPS is provided – **with Caddy**, a container that does it all, or **with nginx or Apache** if one already runs on the server.

## With Caddy

1. Download [`Caddyfile`](../Caddyfile) next to `compose.yaml`.
2. In `.env`:

   ```sh
   COMPOSE_PROFILES=caddy
   UI_DOMAIN=shop.example.com
   # first with Let's Encrypt's staging environment (the certificate isn't trusted yet)
   ACME_CA=https://acme-staging-v02.api.letsencrypt.org/directory
   ```

3. Start it and create an account – the password is asked for twice and not shown:

   ```sh
   mkdir -p ui-data && sudo chown 1000:1000 ui-data
   docker compose up -d
   docker compose exec ui shop-notify-ui set-password admin
   ```

4. Open `https://shop.example.com` – the browser warns about the staging certificate. If the page loads, remove `ACME_CA` from `.env` and run `docker compose up -d` again: Caddy then gets a trusted certificate and renews it on its own.

The certificates are kept in the volume `caddy-data`; deleting it means new certificates, and Let's Encrypt limits how many can be issued per week.

## With nginx or Apache

Run the UI without Caddy; it is then only reachable on `127.0.0.1:3000` of the server (`UI_PORT` changes the port):

```sh
COMPOSE_PROFILES=ui
UI_DOMAIN=shop.example.com
```

```sh
mkdir -p ui-data && sudo chown 1000:1000 ui-data
docker compose up -d
docker compose exec ui shop-notify-ui set-password admin
```

Then forward the host name to it. The proxy has to pass on the host name, the client address (`X-Forwarded-For`, used to limit failed sign-ins) and that the request came in over HTTPS. The UI sets its own security headers. Get the certificate e.g. with [certbot](https://certbot.eff.org/) (`certbot certonly --webroot` or the plugin for your server).

### nginx

```nginx
server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name shop.example.com;

    ssl_certificate /etc/letsencrypt/live/shop.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/shop.example.com/privkey.pem;

    location / {
        proxy_pass http://127.0.0.1:3000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }
}

server {
    listen 80;
    listen [::]:80;
    server_name shop.example.com;
    return 301 https://$host$request_uri;
}
```

### Apache

Needs the modules `ssl`, `proxy`, `proxy_http` and `headers` (`a2enmod ssl proxy proxy_http headers` on Debian and Ubuntu). Apache adds `X-Forwarded-For` by itself.

```apache
<VirtualHost *:443>
    ServerName shop.example.com
    SSLEngine on
    SSLCertificateFile /etc/letsencrypt/live/shop.example.com/fullchain.pem
    SSLCertificateKeyFile /etc/letsencrypt/live/shop.example.com/privkey.pem

    ProxyPreserveHost On
    ProxyPass / http://127.0.0.1:3000/
    ProxyPassReverse / http://127.0.0.1:3000/
    RequestHeader set X-Forwarded-Proto "https"
</VirtualHost>

<VirtualHost *:80>
    ServerName shop.example.com
    Redirect permanent / https://shop.example.com/
</VirtualHost>
```

Both examples are tested as they are (with `localhost` and a test certificate) in the end-to-end test.

If there is more than one proxy in front of the UI that adds to `X-Forwarded-For` (e.g. a load balancer and nginx), set `UI_PROXY_DEPTH` to their number.

## Accounts

```sh
docker compose exec ui shop-notify-ui set-password admin     # create the account or change its password
docker compose exec ui shop-notify-ui list-users             # the accounts and their active sessions
docker compose exec ui shop-notify-ui logout-all admin       # end all sessions of an account
echo "$PASSWORD" | docker compose exec -T ui shop-notify-ui set-password admin --password-stdin
```

- Only who can run commands on the server can manage accounts – there is no sign-up or password reset by e-mail; a forgotten password is simply set again.
- A password needs at least 12 characters. It is stored as a [scrypt](https://en.wikipedia.org/wiki/Scrypt) hash; changing it ends all sessions of the account.
- A sign-in lasts `UI_SESSION_DAYS` (30) days, or until signing out. After 5 failed attempts for an account (or 20 from one address) within 15 minutes, signing in is blocked for the rest of that time.

## Settings

In `.env`; only the UI and Caddy get them – the UI doesn't see the Etsy credentials or the notification targets.

| Variable | Default | Meaning |
|---|---|---|
| `COMPOSE_PROFILES` | – | `caddy` for the UI with Caddy, `ui` for the UI behind your own proxy |
| `UI_DOMAIN` | – | Host name of the UI; requests for other names are rejected |
| `UI_PORT` | `3000` | Port on `127.0.0.1` for your own proxy |
| `UI_SESSION_DAYS` | `30` | Days a sign-in lasts (1–365) |
| `UI_LANGUAGE` | `en` | Language of the UI: `en` (English) or `de` (German) |
| `TZ` | `UTC` | Time zone of the times shown |
| `UI_PROXY_DEPTH` | `1` | Proxies in front of the UI that add to `X-Forwarded-For` |
| `UI_DATA_DIR` | `ui-data` (`/data` in the image) | Directory of the UI's database with the accounts and sessions; set by the image, only needed when running the UI without Docker |
| `API_URL` | `http://127.0.0.1:8080` | Base URL of the API; `compose.yaml` sets `http://api:8080` |
| `ACME_CA` | Let's Encrypt | Certificate authority of Caddy, e.g. the staging environment while trying it out |

## Backups and updates

- Back up `ui-data/` (accounts and sessions) along with `data/`. Without it, the accounts have to be created again – the history itself is in `data/`.
- Update everything together: `docker compose pull && docker compose up -d`. The UI and the poller have the same version number; the UI only works with the API of the same release.
- To turn the UI off, remove `COMPOSE_PROFILES` from `.env` and run `docker compose up -d --remove-orphans`.

## Languages

The UI is available in English (`UI_LANGUAGE=en`, the default) and German (`UI_LANGUAGE=de`); dates, numbers and prices follow the language, times the time zone `TZ`. Messages recorded by the poller, like the error of a poll or a filter of `shops.yml`, are shown as they are.

All texts are in [`ui/src/lib/i18n/`](../ui/src/lib/i18n/): `types.ts` defines every text, `en.ts` and `de.ts` have the English and German ones. To add a language, copy `en.ts` (e.g. to `fr.ts`), translate it including `locale`, and add it to `LANGUAGES` in `index.ts`; the type check reports any text that is missing, and a test checks that every language has the same texts. Then set `UI_LANGUAGE`.

## Troubleshooting

| Problem | Solution |
|---|---|
| `This server only answers for …` (421) | The proxy doesn't pass on the host name (`proxy_set_header Host $host`, `ProxyPreserveHost On`), or `UI_DOMAIN` doesn't match the name in the browser |
| `403 Cross-site … forbidden` when signing in | The proxy doesn't pass on the host name, or the page was opened under another name than `UI_DOMAIN` |
| "The history is not available right now" | The API isn't running or the poller is upgrading its database – `docker compose ps`, `docker compose logs api` |
| Caddy gets no certificate | Check that `UI_DOMAIN` points to the server and ports 80 and 443 are open: `docker compose logs caddy` |
| No account set up yet | `docker compose exec ui shop-notify-ui set-password admin` |
