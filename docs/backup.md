# Updating, backup and restore

Everything Shop Notify knows lives in one SQLite database (`DB_PATH`): `./data/shop-notify.db`
with [Docker](docker.md), `/var/lib/shop-notify/shop-notify.db` as a
[systemd service](systemd.md). Configuration (`.env`, `notify.yml`, templates) is yours to
keep alongside.

## Updating

- Docker: `docker compose pull && docker compose up -d`
- systemd: see [Update](systemd.md#update)

On the first start, a new version upgrades an older database automatically. It first copies
it to `<DB_PATH>.bak-v<old schema version>` (e.g. `shop-notify.db.bak-v4`). The upgrade runs
in one transaction: if it fails, the database stays at the old version and the next start
tries again; an existing backup is kept, so it always is the original. Once the new version
runs fine, the `.bak-v*` files can be deleted.

To go back to an older version after an upgrade, stop Shop Notify and restore the backup
made by the upgrade (see below) – an older version refuses a database of a newer schema
version and names the backup in its error message. Changes since the upgrade are lost.

## Backup

The database uses a write-ahead log (`shop-notify.db-wal`), so copying the file while
Shop Notify runs can give an inconsistent copy. Make a consistent backup with SQLite's own
command, also while it runs:

```sh
sqlite3 data/shop-notify.db ".backup backup.db"
```

When Shop Notify is stopped, the file alone is complete and can simply be copied.

## Restore

Stop Shop Notify (and the API/web UI), replace the database and start again:

```sh
docker compose down
cp backup.db data/shop-notify.db
rm -f data/shop-notify.db-wal data/shop-notify.db-shm
docker compose up -d
```

As a systemd service: `sudo systemctl stop shop-notify`, copy the file to
`/var/lib/shop-notify/shop-notify.db` (owned by the service user), then start it again.

A database belongs to one shop: Shop Notify refuses to start if `ETSY_SHOP_ID` or
`ETSY_SHOP_NAME` resolve to another shop than the one it was created for (a renamed shop
keeps its ID and is fine). Use a new `DB_PATH` for another shop, or delete the database to
start over.

## Things to know

- **Unhealthy** (`docker compose ps`, `shop-notify healthcheck`) means there was no
  successful poll for a while – often Etsy being unreachable or rejecting the API key
  (`ETSY_API_KEY`, `ETSY_SHARED_SECRET`). The log says why.
- Quiet hours and digest times follow the system clock and time zone. If the clock jumps
  (e.g. a Raspberry Pi without a real-time clock that syncs its time after booting), quiet
  hours and digests shift with it; changing `TZ`, the digest cadence, `NOTIFY_DIGEST_TIME` or
  `NOTIFY_DIGEST_DAY` reschedules the next digest at the next start.
