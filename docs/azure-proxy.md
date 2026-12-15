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

## 1. Create the app

```bash
az login
RG=wordcloud-rg; LOC=brazilsouth; PLAN=wordcloud-plan
APP=<name>            # becomes https://<name>.azurewebsites.net

az group create -n $RG -l $LOC
az appservice plan create -g $RG -n $PLAN --is-linux --sku F1     # F1 is free; B1 if it must never sleep
az webapp create -g $RG -p $PLAN -n $APP \
  --container-image-name ghcr.io/carev01/wordcloud-builder-proxy:latest
az webapp config appsettings set -g $RG -n $APP --settings \
  WEBSITES_PORT=8080 \
  UPSTREAM=https://wordcloud-builder.area51.pp.ua \
  PROXY_KEY=$(openssl rand -hex 24)
az webapp update -g $RG -n $APP --https-only true
```

Older CLI versions name the image flag `--deployment-container-image-name`.

## 2. Require Entra ID sign-in

Azure portal, the app, **Authentication**, **Add identity provider**:

- Provider **Microsoft**, tenant type **Workforce**, create a new app registration.
- Supported accounts: **current tenant, single tenant**.
- **Require authentication**; unauthenticated requests: **HTTP 302 redirect**.

To limit it to named people: **Entra ID, Enterprise applications**, the new application,
**Properties**, set **Assignment required** to Yes, then add them under **Users and groups**.

## 3. Make Cloudflare require the secret

Read the key (do not paste it anywhere else):

```bash
az webapp config appsettings list -g $RG -n $APP --query "[?name=='PROXY_KEY'].value" -o tsv
```

In **Security, Security rules**, replace the referrer rule's expression with this one, action Block:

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
