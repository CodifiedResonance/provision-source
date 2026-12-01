// Provision Source, local-first data layer (SKETCH: not wired in).
// Design: design/offline-first/README.md
//
// Loading without a bundler: @powersync/web ships UMD builds
// (exports "./umd", "./umd/worker/db", "./umd/worker/sync"). Keep them in
// /vendor/powersync/ with the wa-sqlite WASM (`npx powersync-web copy-assets`)
// and add them to the service worker cache so the app boots with no network.
// SPIKE: confirm the UMD global name and the worker URL options against the
// pinned SDK version before wiring this in.

const { PowerSyncDatabase, Schema, Table, column, UpdateType } = window.PowerSync; // SPIKE: global name

// ── 1. Local schema (mirrors the sync streams) ─────────────────────────────
const schema = new Schema({
  food: new Table({ slug: column.text, common_name: column.text, category: column.text, default_unit: column.text, aliases: column.text }),
  source_member: new Table({ source_id: column.text, user_id: column.text, member_role: column.text }),
  source: new Table({ slug: column.text, name: column.text, source_type: column.text, active: column.integer, locality: column.text, postcode: column.text, opening_hours: column.text, collection_notes: column.text }),
  lot: new Table({ source_id: column.text, food_id: column.text, external_ref: column.text, best_before: column.text, origin_text: column.text }),
  provision_event: new Table({
    source_id: column.text, food_id: column.text, lot_id: column.text, event_type: column.text, state: column.text,
    quantity: column.real, unit: column.text, price: column.real, currency: column.text, price_basis: column.text,
    note: column.text, truth_class: column.text, evidence_strength: column.integer,
    asserted_at: column.text, valid_until: column.text, actor_user_id: column.text,
    replaces_event_id: column.text, metadata: column.text, recorded_at: column.text,
  }, { indexes: { by_item: ['source_id', 'food_id', 'lot_id', 'asserted_at'] } }),
  current_offer: new Table({ source_id: column.text, food_id: column.text, lot_id: column.text, state: column.text, quantity: column.real, unit: column.text, price: column.real, reserved_quantity: column.real, is_active: column.integer, asserted_at: column.text }),
  claim: new Table({ current_offer_id: column.text, source_id: column.text, claimant_user_id: column.text, quantity: column.real, status: column.text, collection_window_start: column.text, collection_window_end: column.text, note: column.text, created_at: column.text, expires_at: column.text }),
  claim_decision: new Table({ claim_id: column.text, source_id: column.text, decision: column.text, decided_at: column.text, decided_by: column.text, outcome: column.text, outcome_reason: column.text }),
  evidence: new Table({ source_id: column.text, provision_event_id: column.text, evidence_type: column.text, is_public: column.integer, status: column.text, storage_path: column.text }),
  // Only on this phone: uploads the server refused for good, shown as
  // "needs attention" and never retried automatically.
  local_problem: new Table({ table_name: column.text, row_id: column.text, op: column.text, payload: column.text, error: column.text, at: column.text }, { localOnly: true }),
});

export const db = new PowerSyncDatabase({ schema, database: { dbFilename: 'provision-source.db' } });

// ── 2. Supabase connector ────────────────────────────────────────────────────
const POWERSYNC_URL = 'https://<instance>.powersync.journeyapps.com'; // or self-hosted

const APPEND_TABLES = new Set(['provision_event', 'claim_decision', 'evidence']);
const TRANSIENT = e => !e || e.status >= 500 || e.status === 0 || e.status === 401 || /fetch|network|timeout/i.test(e.message || '');

class SupabaseConnector {
  async fetchCredentials() {
    // Works offline: returns the cached session. PowerSync only needs a fresh
    // token to connect, and keeps local reads and writes going without one.
    const { data: { session } } = await sb.auth.getSession();
    if (!session) return null;
    return { endpoint: POWERSYNC_URL, token: session.access_token };
  }

  async uploadData(database) {
    const tx = await database.getNextCrudTransaction();
    if (!tx) return;
    try {
      for (const op of tx.crud) await this.apply(op);
      await tx.complete();
    } catch (e) {
      if (TRANSIENT(e)) throw e;                 // PowerSync retries later
      for (const op of tx.crud) {                // lasting: park it, don't jam the queue
        await database.execute(
          'insert into local_problem (id, table_name, row_id, op, payload, error, at) values (uuid(), ?, ?, ?, ?, ?, ?)',
          [op.table, op.id, op.op, JSON.stringify(op.opData || {}), e.message || String(e), new Date().toISOString()]);
      }
      await tx.complete();
    }
  }

  async apply(op) {
    if (APPEND_TABLES.has(op.table)) {
      if (op.op !== UpdateType.PUT) throw new Error(`${op.table} is append-only`);
      const { error } = await sb.from(op.table).insert({ id: op.id, ...op.opData });
      if (error && error.code !== '23505') throw error;   // 23505 duplicate: already arrived
      return;
    }
    if (op.table === 'source' && op.op === UpdateType.PATCH) {
      const { error } = await sb.rpc('update_source_business_profile', { p_source_id: op.id, p_patch: op.opData });
      if (error) throw error;
      return;
    }
    throw new Error(`No upload rule for ${op.op} on ${op.table}`);
  }
}

export async function start() {
  await db.init();
  await db.connect(new SupabaseConnector());     // safe offline: it reconnects by itself
}

// ── 3. Writing: replaces publish() ──────────────────────────────────────────
// Each change is written locally the moment the trader taps it, with its own
// ID and the tap time. No "Publish" step is needed to keep data safe: the
// queue uploads whenever there's signal. (The button can stay as "Send now".)
export async function recordChange({ sourceId, item, type, userId, sourceName }) {
  const id = crypto.randomUUID();
  const removing = type === 'remove';
  await db.execute(
    `insert into provision_event (id, source_id, food_id, lot_id, event_type, state, quantity, unit, price,
       currency, price_basis, note, truth_class, evidence_strength, asserted_at, valid_until, actor_user_id,
       replaces_event_id, metadata)
     values (?, ?, ?, ?, ?, ?, ?, ?, ?, 'GBP', ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    [id, sourceId, item.foodId, item.lotId || null, eventTypeFor({ type }, item), removing ? 'gone' : stateToDb(item),
     removing ? 0 : Number(item.qty) || 0, item.unit || 'item', removing ? null : priceNumber(item.price),
     priceBasis(item), removing ? 'Withdrawn by source' : (item.note || null),
     truthClass(item.evidence), evidenceStrength(item.evidence),
     new Date().toISOString(),                               // tap time, not publish time
     removing ? null : validUntil(), userId, item.latestEventId || null,
     JSON.stringify({ physical_state: item.state, access: item.access, freshness: item.freshness,
       evidence_label: item.evidence, source_client: 'provision-source-pwa', update_channel: 'source_direct',
       update_label: sourceName, client_item_id: item.id })]);
  return id;
}

export async function decideClaim({ claimId, sourceId, decision }) {
  // Show the result straight away on this phone. The server's outcome
  // ('applied' / 'rejected' + reason) syncs back and is shown if it differs.
  await db.execute(
    'insert into claim_decision (id, claim_id, source_id, decision, decided_at, outcome) values (?, ?, ?, ?, ?, ?)',
    [crypto.randomUUID(), claimId, sourceId, decision, new Date().toISOString(), 'pending']);
}

// ── 4. Reading: live queries, no network ────────────────────────────────────
// "What's on my stall" is worked out on the phone from the ledger: the latest
// event for each item, including ones not uploaded yet. It's the same rule as
// the server's projection, so the two always agree once synced.
export function watchStall(sourceId, onRows) {
  return db.watch(
    `select e.* from provision_event e
       where e.source_id = ?
         and e.asserted_at = (select max(x.asserted_at) from provision_event x
                               where x.source_id = e.source_id and x.food_id = e.food_id
                                 and coalesce(x.lot_id,'') = coalesce(e.lot_id,''))
         and e.event_type not in ('withdraw','sold_out') and e.state not in ('gone','unavailable')
       order by e.asserted_at desc`,
    [sourceId], { onResult: r => onRows(r.rows?._array ?? r.rows) });
}

// Orders, with this phone's latest decision applied over the synced status.
export function watchOrders(sourceId, onRows) {
  return db.watch(
    `select c.*,
            d.decision as my_decision, d.outcome as decision_outcome, d.outcome_reason
       from claim c
       left join claim_decision d on d.id = (select id from claim_decision
                                              where claim_id = c.id order by decided_at desc limit 1)
      where c.source_id = ?
      order by c.created_at desc`,
    [sourceId], { onResult: r => onRows(r.rows?._array ?? r.rows) });
}

// Status line for the header: "All sent" / "3 changes waiting for signal" / "1 needs attention".
export async function syncStatus() {
  const waiting = (await db.getUploadQueueStats()).count;
  const problems = (await db.get('select count(*) as n from local_problem')).n;
  return { connected: db.currentStatus.connected, waiting, problems, lastSynced: db.currentStatus.lastSyncedAt };
}
