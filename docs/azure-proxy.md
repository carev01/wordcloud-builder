# Entra ID sign-in in front of the reader view (Azure App Service)

Executives open `https://<app>.azurewebsites.net`. App Service signs them in with Entra ID, then a
small Caddy proxy (`deploy/azure`, image `ghcr.io/carev01/wordcloud-builder-proxy`) forwards the
request to `https://wordcloud-builder.area51.pp.ua` with a secret header. Cloudflare blocks every
request to that host without the header, so the Azure address is the only way in from outside.

```
browser -> App Service (Entra ID sign-in) -> Caddy proxy -> Cloudflare (secret header) -> tunnel
        -> Traefik -> wordcloud-builder-reader (no admin)
```

The proxy removes App Service's identity headers (`X-MS-*`, which carry the person's tokens)
before forwarding, and replaces any `X-Proxy-Key` a caller sends with the real one.

## 1. Create the app (Azure portal)

The subscription is in the company's Entra tenant, so a single-tenant sign-in covers the readers.

**Create a resource, Web App.**

- Basics: new resource group `wordcloud-rg`; a name (it becomes `https://<name>.azurewebsites.net`;
  turn off "Secure unique default hostname" for the short form); Publish **Container**; OS
  **Linux**; a nearby region; pricing plan **Free F1** (B1 if F1 refuses a container or must never sleep).
- Container: image source **Other container registries**; access **Public**; registry server
  `https://ghcr.io`; image and tag `carev01/wordcloud-builder-proxy:latest`; no startup command.
- Review and create.

**Then, on the app, Settings, Environment variables, App settings**, add and apply:

| Name | Value |
|---|---|
| `WEBSITES_PORT` | `8080` |
| `UPSTREAM` | `https://wordcloud-builder.area51.pp.ua` |
| `PROXY_KEY` | a long random value, e.g. from `openssl rand -hex 24`; keep it out of chats and files |

Under **Settings, Configuration, General settings**, check that **HTTPS Only** is on.

The same with the CLI: `az webapp create ... --container-image-name ghcr.io/carev01/wordcloud-builder-proxy:latest`
and `az webapp config appsettings set`.

## 2. Require Entra ID sign-in

Azure portal, the app, **Authentication**, **Add identity provider**:

- Provider **Microsoft**, tenant type **Workforce**, create a new app registration.
- Supported accounts: **current tenant, single tenant**.
- **Require authentication**; unauthenticated requests: **HTTP 302 redirect**.

To limit it to named people: **Entra ID, Enterprise applications**, the new application,
**Properties**, set **Assignment required** to Yes, then add them under **Users and groups**.

## 3. Make Cloudflare require the secret

In **Security, Security rules**, replace the referrer rule's expression with this one, action
Block, using the value given to `PROXY_KEY`:

```
(http.host eq "wordcloud-builder.area51.pp.ua"
 and not any(http.request.headers["x-proxy-key"][*] eq "<the key>"))
```

## 4. Check

- `https://<app>.azurewebsites.net` in a private window asks for a Microsoft sign-in, then shows
  the word clouds; `/admin` answers 404.
- `https://wordcloud-builder.area51.pp.ua/clouds` opened directly shows Cloudflare's block page.

## Changing the key

Set a new `PROXY_KEY` on the app (it restarts), then put the same value in the Cloudflare rule.
Between the two steps the Azure address is blocked.
