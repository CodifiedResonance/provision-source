# Provision, offline-first

Status: sketch, 1 December 2026. Nothing here is deployed or applied.

## The rule

**Every trader's phone is the authority for that trader's own stall. The cloud is where phones meet, not where truth lives.**

Three choices make this work, and two of them Provision already has:

1. **Everything a phone does is an append.** Offers are already append-only `provision_event` rows. Order decisions become append-only `claim_decision` rows (new). Appends can't conflict: merging two copies just combines the lists.
2. **IDs are made on the phone.** Every event or decision gets a UUID the moment it's tapped. Sending it twice is harmless, because the second copy is a duplicate key and counts as already done.
3. **Two clocks, both recorded.** `asserted_at` is when the trader tapped, on the device's clock. `recorded_at` is when the server received it. The offer projection already orders by `asserted_at` and ignores older events (`where excluded.asserted_at >= current_offer.asserted_at`), so an event that syncs late can never overwrite a newer one.

Orders are already requests (requested → accepted). If two customers order the last 2 kg while offline, both requests reach the trader's phone. The trader accepts one, and the other is declined when its decision syncs. Nothing is oversold, because only the stall decides.

## What changes in the app

Today the Source app reads and writes Supabase over the network, with a small `pending` list in localStorage and a "Publish changes" button. That has three gaps:

| Gap | Effect offline | Fix |
| --- | --- | --- |
| Events get their IDs on the server | A publish that fails halfway sends the events already done again on retry | ID made on the phone at tap time (`crypto.randomUUID()`) |
| `asserted_at` is set at publish time | Changes made at 7am and synced at noon say noon | Stamp the time when the trader taps |
| `pending` is wiped when the date changes | Changes not yet sent are silently lost overnight | Never discard changes that haven't been sent |

With PowerSync, the app reads from and writes to a SQLite database on the phone. A trader's own stall state is worked out on the phone from their own events, so "what's on my stall" never needs the server. Changes upload in the background whenever there's a connection.

```
 tap ──► local SQLite (instant UI) ──► upload queue ──► Supabase ──► PowerSync ──► other phones
                    ▲                                                     │
                    └───────────────── sync stream ◄──────────────────────┘
```

## Pieces

| File | What |
| --- | --- |
| `sync-config.yaml` | PowerSync Sync Streams: what each phone holds |
| `../../supabase/migrations/drafts/offline_foundation.sql` | Draft migration: `recorded_at` and a clock guard, `claim_decision`, `device_key`, the PowerSync publication |
| `client-sketch.js` | Local schema, Supabase connector, upload mapping, the new publish flow, live queries |

## Upload rules

The connector sends queued changes one transaction at a time:

- `provision_event`, `claim_decision`, `evidence`: plain inserts with the phone's ID. A duplicate key (`23505`) means it already arrived, so mark it done.
- Profile edits: these go through `update_source_business_profile` and `update_source_profile` as now. They only change the trader's own row, so the last edit wins.
- **Lasting rejections** (a broken rule, a lost permission) are moved to a `local_problem` table that only exists on the phone, and marked done so they don't block the queue. The app shows them as "1 change needs attention".
- **Temporary failures** (offline, 5xx, an expired token) are left in place, and PowerSync retries them.

A decision the server can't apply doesn't fail the insert either. For example, the customer may have cancelled while the trader was offline. In that case the row is stored with `outcome = 'rejected'` and a reason, and it syncs back to the phone. Nothing jams.

## Signing in offline

Signing in by email link needs the internet once. After that, the phone keeps its session and its local data, and the app works fully with an expired token. Uploads wait until the token can be refreshed. No one gets signed out at the stall.

## Ready for codes and stamps (level 3)

`device_key` holds each phone's public key. The private key is a non-extractable WebCrypto ECDSA P-256 key kept in IndexedDB, and it never leaves the phone. Later:

- **Pre-order code:** the order's ID, stall, items and collection window, signed. The trader scans it with no network and checks it against the customer's synced public key, or against the copy of the claim the trader already holds.
- **Kirkgate Card stamp:** `{stamp_id, source_id, issued_at}` signed by the stall's device. The customer's phone stores it and anyone can check it offline. It's matched up when either phone syncs, and the stamp ID stops it being counted twice.

## Phases

| Phase | What | Needs |
| --- | --- | --- |
| **0. Harden what's there** | Phone-made IDs, tap-time `asserted_at`, keep changes not yet sent, automatic publish when back online | App change only. No new infrastructure. Gets through a Supabase outage like the one on 1 Dec. |
| **1. Local-first** | PowerSync, a local database, stall state worked out on the phone, `claim_decision` | PowerSync (cloud free tier, or self-hosted), the draft migration, a small vendored folder of SDK files |
| **2. Codes and stamps** | `device_key`, signed pre-order codes, signed stamps | Phase 1 |
| **3. Market hub** | A box in the market office keeps the halls in sync with no internet | See below |

**The hub, honestly:** PowerSync replicates *from* one Postgres. A market-office box that keeps working with no internet means that box's Postgres is the main copy for the market and pushes up to the cloud, not the other way round. That's real infrastructure, so it should wait for a pilot. The rules above (appends, phone-made IDs, two clocks) are what keep it possible later without rebuilding the data model.

## Decisions (1 December 2026)

1. **PowerSync is self-hosted.** This keeps the market hub possible, at the cost of running the service ourselves.
2. **Pay on collection.** No card step that needs a network. An order is a promise to collect and pay at the stall.
3. **A phone can be offline for up to 14 days.** The clock guard rejects anything dated earlier.
4. **The app uploads its own photos.** A photo waits in IndexedDB on the phone, linked to its event's ID, and uploads itself once that event has arrived. Retries are safe: the storage path and the evidence row both reuse the photo's own ID. This was built in Phase 0 and carries into Phase 1 unchanged, so the PowerSync attachments helper isn't needed.

## Phase 0: done (1 December 2026)

Shipped in `index.html` (version `1.5.0-offline-phase0`), service worker `v4.2.0`:

- **Boots with no signal.** supabase-js is now in the repo (`vendor/`) and cached by the service worker. Before, it came from a CDN the service worker couldn't cache, so the app couldn't start offline.
- **Opens from the phone.** If this phone knows the signed-in trader's stall, the app shows it at once (about 0.1 s, down from about 7 s offline) and checks the network in the background.
- **Changes are self-contained.** Each change carries its own ID, the time it was tapped and a copy of the item. Sending removes each change only once it has arrived. A duplicate key means it arrived before, so it counts as done.
- **Unsent changes are kept** through the date changing and through background refreshes. Refreshes used to clear the pending list, so edits could be lost even with signal.
- **Sends by itself** when the signal returns, when the app comes back into view, and every minute while changes are waiting.
- **Clear status:** "Offline · 3 waiting", "saved on this phone", and "needs attention" with the server's reason.

Tested in Chrome against a mocked Supabase: cold start with no network; offline open and edit; the date changing; a failed send; the automatic send, which used the same ID on every attempt and the tap time; and a photo taken offline uploading by itself. No page errors.
