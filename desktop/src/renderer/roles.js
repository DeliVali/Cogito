'use strict';

/**
 * The roles in the thread: the plan's card and the Verifier's verdict, live (chat.js) and in a
 * reopened thread (render-history.js).
 */

import { COPY, auditModel } from './roles-view.js';
import { renderProse } from './markdown.js';
import { escapeControlChars } from './sanitize.js';

function el(documentRef, tag, className, text) {
  const node = documentRef.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = escapeControlChars(String(text));
  return node;
}

function buildPlanCard(plan, { open = false } = {}, documentRef = document) {
  if (!plan) return el(documentRef, 'div', 'role-again', COPY.planAgain);
  const card = el(documentRef, 'details', 'role-card');
  card.open = open;
  const summary = el(documentRef, 'summary', 'role-card-head');
  summary.append(el(documentRef, 'span', 'role-card-title', COPY.plan), el(documentRef, 'span', 'role-card-text', plan.problem));
  card.append(summary);
  const body = el(documentRef, 'div', 'role-card-body');
  const part = (title, node) => body.append(el(documentRef, 'div', 'role-card-label', title), node);
  const list = (texts, className) => {
    const node = el(documentRef, 'ol', className);
    for (const text of texts) node.append(el(documentRef, 'li', '', text));
    return node;
  };
  if (plan.constraints && plan.constraints.length) part(COPY.constraints, list(plan.constraints, 'role-list'));
  if (plan.design) {
    const design = el(documentRef, 'div', 'answer-text');
    renderProse(design, plan.design, documentRef);
    part(COPY.design, design);
  }
  if (plan.checks && plan.checks.length) part(COPY.checks, list(plan.checks, 'role-list role-list--code'));
  card.append(body);
  return card;
}

/** `fix()` is given only while it can be done (the live card of the last turn); a reopened
 * thread's card only says what happened. The card reports and offers no commit: whoever wants
 * one asks for it (the person, 2026-12-25). */
function buildAuditCard(event, { fix = null } = {}, documentRef = document) {
  const model = auditModel(event);
  const card = el(documentRef, 'details', `role-card role-card--${model.tone}`);
  card.open = model.open;
  const summary = el(documentRef, 'summary', 'role-card-head');
  summary.append(el(documentRef, 'span', 'role-card-title', model.title), el(documentRef, 'span', 'role-card-text', model.facts.join(' · ')));
  card.append(summary);
  const body = el(documentRef, 'div', 'role-card-body');
  if (model.failures.length) {
    const list = el(documentRef, 'ol', 'role-list');
    for (const text of model.failures) list.append(el(documentRef, 'li', '', text));
    body.append(list);
  }
  for (const check of event.checks || []) {
    body.append(el(documentRef, 'div', 'role-check', `${check.ok === true ? '✓' : check.ok === false ? '✕' : '○'} ${check.command}`));
  }
  for (const file of event.files || []) body.append(el(documentRef, 'div', 'role-check', file));
  card.append(body);
  if (!fix) return card;
  const holder = el(documentRef, 'div', 'role-verdict');
  const actions = el(documentRef, 'div', 'role-actions');
  holder.append(card, actions);
  if (event.approved === false && !event.returned) {
    const button = el(documentRef, 'button', 'role-button', COPY.fix);
    button.type = 'button';
    button.addEventListener('click', () => {
      actions.remove();
      fix();
    });
    actions.append(button);
  } else actions.remove();
  return holder;
}

export { buildAuditCard, buildPlanCard };
