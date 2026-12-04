'use strict';

/**
 * The sidebar's sessions as data (design «Sesiones», 2026-12-02): pure and DOM-free, so the
 * lab tests it in plain Node. `sessions-view.js` draws what this computes.
 *
 * A conversation is the core's `Conversation` (`GET /projects/conversations`): `{id, title,
 * titled, created_at, last_at, messages, archived, open, running}`. Its status comes from
 * main's `sessions:state` (`{selected, sessions: [{id, conversation, title, status}]}`):
 * `working`, `ask`, `unread`, `error` or `idle`, for the conversations open in a window
 * session; a conversation that is not open is idle. Its `elsewhere` lists the open sessions
 * of other projects that are not idle (`elsewhereRows`).
 */

import { SESSIONS } from './strings.js';

const DAY_MS = 24 * 60 * 60 * 1000;
const STATUSES = new Set(['working', 'ask', 'unread', 'error', 'idle']);

/** Accents and case folded away, for the search. */
function fold(text) {
  return String(text || '')
    .normalize('NFD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase();
}

/** Milliseconds since the epoch of an ISO time, or NaN. */
function timeOf(iso) {
  return typeof iso === 'string' && iso ? Date.parse(iso) : NaN;
}

/** Local midnight before `ms`. */
function startOfDay(ms) {
  const day = new Date(ms);
  day.setHours(0, 0, 0, 0);
  return day.getTime();
}

/** Whole local days between `ms` and `now` (0 today, 1 yesterday, …); NaN when unknown. */
function daysAgo(ms, now) {
  if (!Number.isFinite(ms)) return NaN;
  return Math.round((startOfDay(now) - startOfDay(ms)) / DAY_MS);
}

/** «14:58», on the 24-hour clock the rest of the window uses. */
function clock(ms) {
  const at = new Date(ms);
  return `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
}

/** The title a row shows: the person's, else the first message's, else «Nueva sesión». */
function titleOf(conversation) {
  const title = conversation && typeof conversation.title === 'string' ? conversation.title.replace(/\s+/g, ' ').trim() : '';
  return title || SESSIONS.untitled;
}

/** The group a conversation falls in by its newest message: «Hoy», «Ayer», «Esta semana»
 * (the six days before yesterday) or «Antes». One with no time yet is today's: it was just
 * made. */
function groupKey(conversation, now) {
  const last = timeOf(conversation && (conversation.last_at || conversation.created_at));
  const days = daysAgo(last, now);
  if (!Number.isFinite(days) || days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  if (days < 7) return 'week';
  return 'older';
}

/** «hace 12 min» for a time `now - ms` ago. */
function agoText(ms, now) {
  const minutes = Math.floor(Math.max(0, now - ms) / 60000);
  if (minutes < 1) return SESSIONS.justNow;
  if (minutes < 60) return SESSIONS.minutesAgo(minutes);
  return SESSIONS.hoursAgo(Math.floor(minutes / 60));
}

/** When, for an idle row: «14:58» today, «ayer, 18:40», «lun, 11:02» this week, «12 nov»
 * before. Empty when the conversation has no time. */
function whenText(conversation, now) {
  const last = timeOf(conversation && (conversation.last_at || conversation.created_at));
  if (!Number.isFinite(last)) return '';
  const days = daysAgo(last, now);
  if (days <= 0) return clock(last);
  if (days === 1) return SESSIONS.yesterdayAt(clock(last));
  if (days < 7) return SESSIONS.dayAt(SESSIONS.weekdays[new Date(last).getDay()], clock(last));
  const at = new Date(last);
  return `${at.getDate()} ${SESSIONS.months[at.getMonth()]}`;
}

/** A row's second line: what it is doing when that matters, else when it last spoke. */
function metaFor(conversation, status, now) {
  switch (status) {
    case 'working':
      return SESSIONS.working;
    case 'ask':
      return SESSIONS.ask;
    case 'error':
      return SESSIONS.error;
    case 'unread': {
      const last = timeOf(conversation && conversation.last_at);
      return SESSIONS.done(Number.isFinite(last) ? agoText(last, now) : SESSIONS.justNow);
    }
    default:
      return whenText(conversation, now);
  }
}

/** conversation id -> `{sid, status}` for the ones open in a window session. */
function openIndex(state) {
  const index = new Map();
  for (const entry of (state && Array.isArray(state.sessions) ? state.sessions : [])) {
    if (!entry || typeof entry.conversation !== 'string') continue;
    index.set(entry.conversation, { sid: entry.id, status: STATUSES.has(entry.status) ? entry.status : 'idle' });
  }
  return index;
}

/** Whether `conversation` matches the search `query` (its words, in any order, accents
 * and case ignored). An empty query matches everything. */
function matches(conversation, query) {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const title = fold(titleOf(conversation));
  return words.every((word) => title.includes(word));
}

/**
 * The rows, grouped as the design draws them: `[{key, label, rows: [{id, sid, title, meta,
 * status, selected}]}]`, groups in order (Hoy, Ayer, Esta semana, Antes), empty ones left
 * out, rows newest first. `state` is main's `sessions:state`; `conversations` defaults to
 * its list. An open session whose conversation the list does not have yet (a new one
 * before its first message) is drawn too, as today's newest.
 */
function buildGroups(state, { now = Date.now(), query = '', conversations = null } = {}) {
  const list = Array.isArray(conversations) ? conversations : state && Array.isArray(state.conversations) ? state.conversations : [];
  const index = openIndex(state);
  const selected = state && typeof state.selected === 'string' ? state.selected : null;
  const known = new Set(list.map((entry) => entry && entry.id));
  // An open session the list does not have yet.
  const extra = (state && Array.isArray(state.sessions) ? state.sessions : [])
    .filter((entry) => entry && entry.conversation && !known.has(entry.conversation))
    .map((entry) => ({ id: entry.conversation, title: entry.title || '', last_at: null, archived: false }));
  const all = [...extra, ...list].filter((entry) => entry && typeof entry.id === 'string' && !entry.archived);
  const sorted = all
    .map((entry, order) => ({ entry, order, at: timeOf(entry.last_at || entry.created_at) }))
    .sort((a, b) => (Number.isFinite(b.at) ? b.at : Infinity) - (Number.isFinite(a.at) ? a.at : Infinity) || a.order - b.order);
  const groups = new Map([
    ['today', []],
    ['yesterday', []],
    ['week', []],
    ['older', []],
  ]);
  for (const { entry } of sorted) {
    if (!matches(entry, query)) continue;
    const open = index.get(entry.id) || null;
    const status = open ? open.status : 'idle';
    groups.get(groupKey(entry, now)).push({
      id: entry.id,
      sid: open ? open.sid : null,
      title: titleOf(entry),
      meta: metaFor(entry, status, now),
      status,
      selected: Boolean(open && open.sid === selected),
    });
  }
  return [...groups]
    .filter(([, rows]) => rows.length)
    .map(([key, rows]) => ({ key, label: SESSIONS.groups[key], rows }));
}

/**
 * «Otros proyectos»: the open sessions of other projects that are not idle (main's
 * `elsewhere`), as rows `{sid, title, project, projectRoot, meta, status}`, the title read
 * «<proyecto> · <título>». Kept in main's order; filtered by the same search.
 */
function elsewhereRows(state, { now = Date.now(), query = '' } = {}) {
  const list = state && Array.isArray(state.elsewhere) ? state.elsewhere : [];
  const rows = [];
  for (const entry of list) {
    if (!entry || typeof entry.id !== 'string' || !entry.id) continue;
    const status = STATUSES.has(entry.status) && entry.status !== 'idle' ? entry.status : null;
    if (!status) continue;
    const project = typeof entry.project === 'string' ? entry.project : '';
    const title = SESSIONS.elsewhereRow(project, titleOf(entry));
    if (!matches({ title }, query)) continue;
    // An unseen end says when main saw it; without that time it says only that it ended.
    const meta =
      status === 'unread'
        ? Number.isFinite(timeOf(entry.endedAt))
          ? metaFor({ last_at: entry.endedAt }, status, now)
          : SESSIONS.ended
        : metaFor(null, status, now);
    rows.push({
      sid: entry.id,
      title,
      project,
      projectRoot: typeof entry.projectRoot === 'string' ? entry.projectRoot : '',
      meta,
      status,
    });
  }
  return rows;
}

/** The rows in the order drawn, for Ctrl+Tab. */
function flatRows(groups) {
  return groups.flatMap((group) => group.rows);
}

/** The row `step` (1 or -1) away from the selected one, wrapping; null when there is none
 * to go to. */
function stepFrom(groups, step) {
  const rows = flatRows(groups);
  if (rows.length < 2) return null;
  const at = rows.findIndex((row) => row.selected);
  const from = at === -1 ? (step > 0 ? -1 : 0) : at;
  return rows[(from + step + rows.length) % rows.length];
}

/** The selected session's title for the title bar and the thread tab, or ''. */
function selectedTitle(state) {
  if (!state || !Array.isArray(state.sessions)) return '';
  const open = state.sessions.find((entry) => entry && entry.id === state.selected);
  if (!open) return '';
  const listed = Array.isArray(state.conversations)
    ? state.conversations.find((entry) => entry && entry.id === open.conversation)
    : null;
  return titleOf(listed || { title: open.title });
}

/** Whether any open session has a turn under way, of this project or another one: the model
 * switch waits for it. */
function anyWorking(state) {
  const working = (list) => Array.isArray(list) && list.some((entry) => entry && entry.status === 'working');
  return Boolean(state && (working(state.sessions) || working(state.elsewhere)));
}

/** Whether `sid` is an open session of another project (main's `elsewhere`). */
function isElsewhere(state, sid) {
  return Boolean(sid && state && Array.isArray(state.elsewhere) && state.elsewhere.some((entry) => entry && entry.id === sid));
}

/** The status of the window session `sid`, or 'idle'. */
function statusOfSession(state, sid) {
  const open = state && Array.isArray(state.sessions) ? state.sessions.find((entry) => entry && entry.id === sid) : null;
  return open && STATUSES.has(open.status) ? open.status : 'idle';
}

/** Whether the window session `sid` has a turn under way: working, or waiting on the person,
 * since a card waits inside a turn. A session drawn from history draws that turn's events
 * from there, the rest of it included once its card is answered. */
function turnUnderWay(state, sid) {
  const status = statusOfSession(state, sid);
  return status === 'working' || status === 'ask';
}

export {
  fold,
  titleOf,
  groupKey,
  whenText,
  metaFor,
  matches,
  buildGroups,
  elsewhereRows,
  flatRows,
  stepFrom,
  selectedTitle,
  anyWorking,
  isElsewhere,
  statusOfSession,
  turnUnderWay,
};
