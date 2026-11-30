# Documentation

The [README](../README.md) gives the overview and a quick start; these pages go into
detail.

## Setting up

- [Creating an Etsy app](etsy-app.md) – the API key Shop Notify needs
- [Running with Docker](docker.md) – images, tags, Compose and updates
- [Running as a systemd service](systemd.md) – the alternative to Docker, e.g. on
  Raspberry Pi OS
- [Updating, backup and restore](backup.md) – database upgrades, backups and moving back

## Using

- [Notifications](notifications.md) – e-mail, ntfy, Telegram and more, pictures and
  message templates
- [Filters](filters.md) – which new items you are notified about
- [Multiple shops](multiple-shops.md) – several shops in one instance, with their own
  recipients and filters
- [Events](events.md) – back in stock, price changes, sold out and almost sold out
- [Web UI](web-ui.md) – the listings and the history in the browser, with sign-in

## Reference

- [Read-only API](api.md) – the history as JSON
- [Architecture](architecture.md) – modules, the poll cycle and the database
- [Security](security.md) – what is protected and why
- [Contributing](../CONTRIBUTING.md), [reporting a vulnerability](../SECURITY.md),
  [changelog](../CHANGELOG.md)
