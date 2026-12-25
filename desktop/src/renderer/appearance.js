'use strict';

/**
 * Pure models for «Apariencia» in «Configuración»: one row per setting, top to bottom
 * as the design draws them (Tema, Cambiar con el sistema, Letra, Letra de código, Tamaño, Nivel
 * de detalle). No DOM here: tools-window.js draws these, and theme.js applies the
 * state to the page.
 *
 * The state is what `appearance:get` answers (src/main/appearance.js): `{theme, follow, day,
 * night, font, mono, size, effective, nature}`. The main process saves and applies it;
 * these only say what each row shows and which choice is on.
 */

import { TOOLS_WINDOW } from './strings.js';

/** Every theme, in the order «Apariencia» shows them; `window` is the page's `--window`. The same
 * table as src/main/appearance.js's, which a lab test compares. */
const THEMES = Object.freeze([
  Object.freeze({ id: 'platino', name: 'Platino', nature: 'light', window: '#d9e2f0' }),
  Object.freeze({ id: 'cielo', name: 'Cielo', nature: 'light', window: '#e0f5ff' }),
  Object.freeze({ id: 'aqua', name: 'Aqua', nature: 'light', window: '#c1effa' }),
  Object.freeze({ id: 'pradera', name: 'Pradera', nature: 'light', window: '#d4f0d5' }),
  Object.freeze({ id: 'cristal', name: 'Cristal', nature: 'light', window: '#f4f7fc' }),
  Object.freeze({ id: 'grafito', name: 'Grafito', nature: 'dark', window: '#1b2331' }),
  Object.freeze({ id: 'aurora', name: 'Aurora', nature: 'dark', window: '#081d3e' }),
  Object.freeze({ id: 'laguna', name: 'Laguna', nature: 'dark', window: '#08302d' }),
]);
const DEFAULT_THEME = 'platino';
const SIZES = Object.freeze([90, 100, 110, 125]);
/** The fonts styles.css starts with, both bundled (fonts.css). */
const DEFAULT_FONT = 'Open Sans';
const DEFAULT_MONO = 'IBM Plex Mono';

function themeById(id) {
  return THEMES.find((theme) => theme.id === id) || null;
}

/**
 * A family name that may go into CSS, as src/main/appearance.js's `fontName` checks it: no
 * quotes, semicolons, braces, backslashes, angle brackets or control characters. Null for
 * anything else.
 */
function fontName(value) {
  if (typeof value !== 'string') return null;
  const name = value.trim();
  if (!name || name.length > 100) return null;
  // eslint-disable-next-line no-control-regex
  if (/["';{}\\<>\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(name)) return null;
  return name;
}

const natureLabel = (nature) => TOOLS_WINDOW.theme.natures[nature] || '';

/** «Tema»: a card per theme, `active` on the one in use. A state not yet read marks none, so
 * the row never claims a choice the main process did not report. */
function themeSettingModel(state = {}) {
  const inUse = themeById(state.effective) ? state.effective : null;
  const current = themeById(inUse);
  return {
    key: 'theme',
    label: TOOLS_WINDOW.theme.label,
    kind: 'themes',
    // The card in use is then the desktop's pick, not a choice of its own.
    following: state.follow === true,
    current: current ? TOOLS_WINDOW.theme.current(current.name, natureLabel(current.nature)) : '',
    options: THEMES.map((theme) => ({
      value: theme.id,
      label: theme.name,
      nature: natureLabel(theme.nature),
      active: theme.id === inUse,
    })),
  };
}

/** «Cambiar con el sistema»: a switch, and while it is on, the day and night themes. */
function followSettingModel(state = {}) {
  const pick = (nature, value) =>
    THEMES.filter((theme) => theme.nature === nature).map((theme) => ({ value: theme.id, label: theme.name, active: theme.id === value }));
  return {
    key: 'follow',
    label: TOOLS_WINDOW.follow.label,
    kind: 'switch',
    on: state.follow === true,
    known: typeof state.follow === 'boolean',
    slots: state.follow === true
      ? [
          { key: 'day', label: TOOLS_WINDOW.follow.day, options: pick('light', state.day) },
          { key: 'night', label: TOOLS_WINDOW.follow.night, options: pick('dark', state.night) },
        ]
      : [],
  };
}

/**
 * «Letra» or «Letra de código»: the bundled fonts, then the installed ones. A saved font no
 * longer offered (uninstalled since) stays listed, so the choice shown is the one saved.
 */
function fontSettingModel(key, state = {}, fonts = {}) {
  const mono = key === 'mono';
  const standard = mono ? DEFAULT_MONO : DEFAULT_FONT;
  const bundled = (mono ? fonts.bundledMono : fonts.bundled) || [standard];
  const installed = [...((mono ? fonts.installedMono : fonts.installed) || [])];
  const value = fontName(state[key]);
  if (value && !bundled.includes(value) && !installed.includes(value)) installed.unshift(value);
  const option = (name) => ({
    value: name,
    label: name === standard ? TOOLS_WINDOW.font.standard(name) : name,
    active: name === value,
  });
  const groups = [{ label: TOOLS_WINDOW.font.bundled, options: bundled.filter(fontName).map(option) }];
  if (installed.length) groups.push({ label: TOOLS_WINDOW.font.installed, options: installed.filter(fontName).map(option) });
  return { key, label: mono ? TOOLS_WINDOW.font.mono : TOOLS_WINDOW.font.label, kind: 'select', value, groups };
}

/** «Tamaño»: four sizes, as a segmented choice. */
function sizeSettingModel(state = {}) {
  return {
    key: 'size',
    label: TOOLS_WINDOW.size.label,
    kind: 'choice',
    options: SIZES.map((size) => ({ value: size, label: TOOLS_WINDOW.size.value(size), active: size === state.size })),
  };
}

/** «Nivel de detalle»: whether what a turn did starts folded in its line (work-line.js). Kept by
 * the page itself, not by the main process: it changes no window. */
function detailSettingModel(level = 'brief') {
  return {
    key: 'detail',
    label: TOOLS_WINDOW.detail.label,
    kind: 'choice',
    options: ['brief', 'full'].map((value) => ({ value, label: TOOLS_WINDOW.detail[value], active: value === level })),
  };
}

/** Every row of «Apariencia», top to bottom. `state` is what `appearance:get` answered, `fonts`
 * what `appearance:fonts` did, `detail` the level of detail. */
function settingModels(state = {}, fonts = {}, detail = 'brief') {
  return [
    themeSettingModel(state),
    followSettingModel(state),
    fontSettingModel('font', state, fonts),
    fontSettingModel('mono', state, fonts),
    sizeSettingModel(state),
    detailSettingModel(detail),
  ];
}

export {
  THEMES,
  DEFAULT_THEME,
  SIZES,
  DEFAULT_FONT,
  DEFAULT_MONO,
  themeById,
  fontName,
  themeSettingModel,
  followSettingModel,
  fontSettingModel,
  sizeSettingModel,
  detailSettingModel,
  settingModels,
};
