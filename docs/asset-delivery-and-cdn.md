# Roblox asset delivery and the CDN

How the Roblox client finds and caches asset files, and how Fleasion keeps replacement rules applied through it. Verified in December 2026 against the macOS client and the Android client through Sober (V3 batches); recheck after major client updates.

## Lookup and the redirect cache

The client gets most assets in two steps:

1. It asks asset delivery (`/v1/assets/batch`, `/v2/...` or `/v3/assets/batch`, or single-asset `/v1/asset?id=` and `/v2/assetId/{id}`) where an asset lives, and receives a signed CDN URL
2. It downloads that URL and stores it in its redirect cache (`rbx-storage.db`), so later loads skip step 1

The redirect cache is reused after server hops, retries and ranged audio reads. A replacement that only rewrites the CDN download once, keyed by the original URL, is lost the next time the client uses its cached link, and the original then stays in the client's cache until it is cleared. ID swaps are unaffected because they change step 1, so the client caches the replacement's link.

## Removed assets

If an entry is dropped from a batch, the client treats it as "No response from AD" and asks again. It accepts asset delivery's own not-found error as final. That error has a different shape in V1/V2 responses and in V3 responses (per-asset `errors` inside the `assets` envelope).

The client does not remember that an asset was missing. Games keep requesting removed assets whenever objects using them spawn, one entry per texture format, so steady repeat requests for removed IDs are expected.

## The prewarm stream

When joining a place, the client sends `POST /v3/assets/prewarm` with `{"target":{"place":{"placeId":N}}}` (usage context `preloading-bundling`, `Accept: text/event-stream`). The answer is a server-sent event stream, gzip compressed and chunked:

```txt
event: bundle
data: {"target":{"place":{"placeId":292439477}},"bundleVersion":"..."}

event: asset
data: {"assetId":889643849,"assetTypeId":3,"versionNumber":1,"location":"https://fts.rbxcdn.com/v2/sc7/...?__token__=...","requestKey":{"id":"889643849","requestedAssetType":"Audio"}}

event: done
data: {"complete":true}
```

- A bundle holds around 2,000 assets: meshes, sounds, images, SolidModels and TexturePack slots, often at several quality levels. `requestKey` repeats how the entry was asked for (`encodedContentRepresentationPriorityList`, `xCacheSplit`, `doNotFallbackToBaselineRepresentation`)
- Links stay valid for one to three days
- On some joins the client downloads hundreds of these files right away, about half a second after the stream ends, without any batch lookup. On others it looks the same assets up in batches first. What decides between the two is not known
- Rules keyed by asset ID cannot see those direct downloads. This is why replacements sometimes failed until the cache had been cleared several times

## CDN paths

The last path segment of an `fts.rbxcdn.com` URL is the MD5 of the file's bytes, so a path is stable across sessions and changes only when the file does. Byte-identical files share one path, even across different assets; TexturePacks commonly share slot files such as normal maps.

## Which file the client gets

The file depends on the requested representation, not only the asset ID. V3 entries carry it in `representation.priorityList`.

- **Meshes:** the client asks for `{"format": "fmd", "majorVersion": "1.0.1", "fidelity": "ALL"}`, which is a different file from the default answer of `/v2/assetId/{id}`
- **TexturePacks:** the asset itself resolves to an XML manifest. Each slot is a separate entry for the same asset ID with a ktx2 representation whose base64 fidelity encodes the slot in byte 0 bits 5-6 (`(b0 & 0x60) >> 5`: 0 color, 1 normal, 2 ORM) and quality in the remaining bits. Clients differ in the fidelity bytes they send

## How Fleasion handles this

### Durable replacement links

File and URL replacements give each replaced asset its own Fleasion CDN URL instead of relying on the original URL. That URL answers every request and is rebuilt from the current rules if its route expired (Fleasion restart, config change, eviction). With no rule left, the client is sent to the normal asset endpoint and gets the original. Tokens are derived from asset, slot, type, replacement and config version, so an unchanged replacement keeps the same link and the client downloads it once. Routes that depend on the original bytes (filtered sounds, rig-matched animations, multi-format V2 textures) stay registered until the config changes. `FLEASION_ASSET_SYNTHETIC_CDN=0|1` overrides the default.

Removed batch entries are answered with asset delivery's not-found error in the request's format, and a batch whose entries are all removed never reaches Roblox.

### Prewarm filter

When any enabled rule exists, Fleasion buffers the prewarm response (about half a second), drops the `asset` events of every asset a rule covers, and forwards the rest unchanged (`src/fleasion/proxy/assets/prewarm.py`). An asset counts as covered by its ID, an `id:slot` rule, its asset type (by ID or name, including `TexturePack:slot` and the virtual animation types) or a filtered rule. The client then looks those assets up in batches, where every rule applies. Everything else keeps Roblox's preloading. Each prewarm is logged with how many events were held back. Without rules the stream reaches the client unchanged.

### Prewarm scraping

Files the client downloads straight from the prewarm never appear in a batch, so the cache scraper reads the stream as well. While the scraper is on, Fleasion buffers the prewarm response even without rules, and registers the ID, type and CDN link of every `asset` event it forwards. Events held back by the filter are skipped, because the client looks those assets up in batches. TexturePack slots come from the fidelity in `requestKey.encodedContentRepresentationPriorityList`, which holds the same base64 JSON as the batch field `contentRepresentationPriorityList`.

With no rules and the scraper off, the stream is relayed without buffering.

## Known limits and open questions

- What decides whether the client downloads prewarmed files directly or looks them up first is unknown
- If clear-cache-on-launch is off, the client's redirect cache can hold an original link from a session before a rule existed
- Requests by asset version or by hash cannot be matched by asset ID
- Turning off an ID swap mid-session has no effect until the client's cache is cleared, because the client cached the replacement's link under the original ID
- If Fleasion exits while the client keeps running in hosts-file mode, cached Fleasion links fail for the rest of that session
