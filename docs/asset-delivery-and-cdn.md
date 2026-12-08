# Roblox asset delivery and the CDN

How the Roblox client finds and caches asset files, and how Fleasion keeps replacement rules applied through it. Verified against the Android client through Sober (V3 batches) in December 2026; recheck after major client updates.

## Lookup and the redirect cache

The client gets an asset in two steps:

1. It asks asset delivery (`/v1/assets/batch`, `/v2/...` or `/v3/assets/batch`, or single-asset `/v1/asset?id=` and `/v2/assetId/{id}`) where an asset lives, and receives a signed CDN URL
2. It downloads that URL and stores it in its redirect cache (Sober: `rbx-storage.db`), so later loads skip step 1

The redirect cache is reused after server hops, retries and ranged audio reads. A replacement that only rewrites the CDN download once, keyed by the original URL, is therefore lost the next time the client uses its cached link, and the original then sits in the client's cache until it is cleared. ID swaps are unaffected because they change step 1, so the client caches the replacement's link.

## Removed assets

If an entry is dropped from a batch, the client treats it as "No response from AD" and asks again. It accepts asset delivery's own not-found error as final. That error has a different shape in V1/V2 responses and in V3 responses (per-asset `errors` inside the `assets` envelope).

The client does not remember that an asset was missing. Games keep requesting removed assets whenever objects using them spawn, one entry per texture format, so steady repeat requests for removed IDs are expected.

## Direct CDN downloads

On some joins the client downloads around a thousand files straight from `fts.rbxcdn.com` without any asset-delivery lookup the proxy can see. When it happens it looks random from the client's side: the same game and an empty cache can produce either kind of join. During such a join the client looks up far fewer assets than on a normal join, while downloading roughly the same files. Rules keyed by asset ID cannot match these downloads, so originals load. This is the usual reason a replacement "sometimes" fails and comes back only after several cache clears.

Where the client gets these links is not known. Candidates are the game-server connection (not HTTPS), a Roblox host that is not decrypted, and `contentdelivery.roblox.com`. The handling below does not depend on the source.

## CDN paths are content addressed

The last path segment of an `fts.rbxcdn.com` URL is the MD5 of the file's bytes. For example, `/v2/sc1/956b3cf0544df2af0c1657f4b7ebe14d` serves a file whose MD5 is `956b3cf0544df2af0c1657f4b7ebe14d`.

- A path is stable across sessions and long gaps. Only the signed query (`__token__`, `Expires`) expires
- A path changes only when the file changes, such as an asset update or a re-encode
- Byte-identical files share one path, even across different assets. TexturePacks commonly share slot files such as normal maps

## Which file the client gets

The file depends on the requested representation, not only on the asset ID. V3 entries carry it in `representation.priorityList`.

- **Meshes:** the client asks for `{"format": "fmd", "majorVersion": "1.0.1", "fidelity": "ALL"}`, which is a different file from the default answer of `/v2/assetId/{id}`
- **TexturePacks:** the asset itself resolves to an XML manifest. Each slot is a separate entry for the same asset ID with a ktx2 representation whose base64 fidelity encodes the slot in byte 0 bits 5-6 (`(b0 & 0x60) >> 5`: 0 color, 1 normal, 2 ORM) and quality in byte 1 bits 6-7. The Sober client sends `CEA=`, `KEA=` and `SEA=` with `doNotFallbackToBaseline: true`. Other fidelity bytes for the same slot return different files, so slot request shapes must be taken from the client, not guessed
- Responses echo the chosen representation in `contentRepresentationSpecifier`, but that echo has been seen reporting slot 0 for distinct slot files, so slots should be read from the request

## V3 batch API notes

- Each entry needs a version strategy, for example `"version": {"stable": {}}`. Without it the entry fails with `INVALID_REQUEST`
- `assetType` is optional; answers include `assetTypeId`
- Per-asset errors include `PERMISSION_DENIED` (private), `ASSET_VERSION_NOT_FOUND` (missing) and `INVALID_REQUEST` (malformed entry, or an ID above 2^63-1). Only the first two describe the asset
- Audio needs an authenticated request
- 50 entries per request work

## How Fleasion handles this

### Durable replacement links

File and URL replacements give each replaced asset its own Fleasion CDN URL instead of relying on the original URL. That URL answers every request and is rebuilt from the current rules if its route expired (Fleasion restart, config change, eviction). With no rule left, the client is sent to the normal asset endpoint and gets the original. Tokens are derived from asset, slot, type, replacement and config version, so an unchanged replacement keeps the same link and the client downloads it once. Routes that depend on the original bytes (filtered sounds, rig-matched animations, multi-format V2 textures) stay registered until the config changes. `FLEASION_ASSET_SYNTHETIC_CDN=0|1` overrides the default.

Removed batch entries are answered with asset delivery's not-found error in the request's format.

### Learned CDN locations

Fleasion remembers which asset each original CDN path delivers, so rules also apply to direct downloads (`src/fleasion/proxy/addons/learned_locations.py`).

**Index:** `~/.config/Fleasion/asset_locations.json`, outside the cache folder so automatic cache clears on launch and exit keep it. It holds query-free locations (up to 65,536, up to 8 assets per path), asset types, up to four of the client's V3 entry shapes per asset type and per TexturePack slot (keys like `4` and `63:1`; a client may ask for one type in several ways, such as images at two qualities), and when each rule target was last looked up. Writes are debounced to once per 15 seconds.

A manual Clear Cache (footer button or tray) also forgets the learned locations, asset types and lookup times, keeping only the client's request shapes, and immediately learns every enabled rule target again if the proxy is running.

**Learning:**

- Batch responses, paired with their request entries by `requestId` only, so a wrong pairing is never stored
- Direct `/v1/asset` and `/v2/assetId` responses
- Removed entries are still forwarded to Roblox after the routed entries, and their answers are replaced with the removal error. The client sees no difference, and Fleasion learns the exact file the client would download
- Prelearn, on a background thread at proxy start and two seconds after any in-app config or rule change. It covers enabled configs and rules only (`packId:slot` rules target their pack). A target Roblox answered for, including a refusal as private or missing, is looked up again only after 24 hours, which catches updated files without repeating the work on every proxy restart or client switch. Unanswered targets are retried on the next run:
  1. Default files and asset types in V3 batches of 50
  2. The client's own files, by replaying each of the client's saved entry shapes for each target's type and for each TexturePack slot. A shape not seen before, as after a client update or switch, is replayed immediately for every target of that type; each shape is replayed at most once per target per session, so a client switching between known shapes costs nothing

Normal lookups never wait on learning. A file that is not learned yet passes through unchanged.

**Applying rules to a learned direct download:**

- An exact asset rule beats a type rule; a replacement beats a removal
- A removed asset gets `404`. A removed TexturePack slot (`id:slot` or `TexturePack:slot`) gets a blank KTX2, as in batches, so the rest of the pack loads; removing the whole pack gets `404`
- A shared path is only routed when every asset it belongs to resolves to the same route
- A URL that a batch handed to the client under the current rules is left alone, since that batch already applied them. After a rule change, learned routes apply to it again
- Left to their batch routes: assets with filtered rules, replacements that need per-request conversion (SolidModel, `.obj`, `.bin`, `.rbxmx`), and ID swaps of TexturePack slots

### Diagnostics and experiments

- With `FLEASION_ASSET_TRACE=1`, each CDN request records `solicited=True|False` (whether this session handed out the URL) and `learned_ids=` (assets known for the path). A direct-download join shows up as many `solicited=False` lines. Caught downloads log `Caught direct CDN download of <id>; applying its rule (<kind>)`
- `FLEASION_BLOCK_UNSOLICITED_CDN=1` refuses `fts.rbxcdn.com` downloads this session never handed out, with a `403` that resembles an expired link. It is off by default; whether the client falls back to a lookup after a refusal is unconfirmed

## Known limits and open questions

- The source of direct-download links, and what decides when a join uses them, are unknown
- Config files edited outside Fleasion are not prelearned until the next start
- Requests by asset version or by hash cannot be matched by asset ID
- Turning off an ID swap mid-session has no effect until the client's cache is cleared, because the client cached the replacement's link under the original ID
- If Fleasion exits while the client keeps running in hosts-file mode, cached Fleasion links fail for the rest of that session
