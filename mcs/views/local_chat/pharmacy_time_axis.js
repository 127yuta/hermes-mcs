"use strict";
// #1813. Shared coordinates for the drug timeline and the symptom plot.
//
// Two kinds of time values pass through here, and they are never interchangeable:
//
//   range  An inclusive calendar-date range {from, to}. Calendar dates are plain
//          "YYYY-MM-DD" strings. They are never converted through the browser's
//          time zone or a UTC epoch: they compare and shift lexicographically or
//          through dayOf/monthDates, which pin them to UTC midnight only as a
//          calculation device. A calendar date is not a moment.
//   moment An observed or recorded instant with an explicit precision
//          ("minute" or "day"). A moment whose time is unknown is precision
//          "day" and must never be rendered as 00:00. A time interval of
//          moments includes its start and excludes its end.
//
// The rendering right edge is internal only: a range's inclusive last day is
// drawn through the boundary of the next day. Callers pass inclusive calendar
// dates; the ratios here already span the whole last day, so no caller converts
// anything itself.
//
// view is {from, to}: the inclusive calendar dates the window shows. Nothing
// here decides courses, expectations or schedules; this is geometry only.

// Inclusive calendar-day count of the range from..to. Reversed input yields a
// non-positive count and callers treat it as empty before placing anything.
const axisDayCount = (from, to) => Math.round((dayOf(to) - dayOf(from)) / 864e5) + 1;

// Does the inclusive range start..end overlap the window at all? Open-ended
// (no end) reaches the window end. Reversed ranges never overlap, and a reversed
// window is a separate case again: it holds no days, so nothing overlaps it.
function axisInside(view, start, end) {
  if (!start) return false;
  if (end && start > end) return false;
  if (view.from > view.to) return false;
  return start <= view.to && (!end || end >= view.from);
}

// Clip an inclusive range's edges to the window, keeping the input's exact edge
// rules: an over-running end lands on the window end, and a falsy end keeps the
// historical single-day placement of the callers that pass one. This is pure
// edge geometry: it does not decide whether the range belongs in the window at
// all, which is axisInside's question, so the answer is never null.
function axisClipRange(view, start, end) {
  const first = start < view.from ? view.from : start;
  const last = !end || end > view.to ? (end ? view.to : first) : end;
  return {first, last};
}

// Off-screen continuation and edge detection for a clipped range: does the
// true range continue before the window's first day or after its last?
function axisContinues(view, start, end) {
  return {before: !!start && start < view.from, after: !end || end > view.to};
}

// Position ratios of a clipped inclusive range, as percentages of the window.
// The span is never below one day and never negative; a reversed or empty input
// still yields a finite ratio, so no width can be NaN.
function axisRatios(view, first, last) {
  // A reversed or empty window has no positive divisor; clamping to one day keeps every
  // ratio finite instead of NaN or infinite, which is all geometry may promise for input
  // the callers already reject before placing anything. A sound one-day window is 100%.
  const total = Math.max(axisDayCount(view.from, view.to), 1);
  return {
    from: (axisDayCount(view.from, first) - 1) / total * 100,
    span: Math.max(axisDayCount(first, last), 1) / total * 100,
  };
}

// Clip and position in one step, as the shared geometry of every mark on the
// axis. Returns {first, last, from, span, continues} or null when the range is
// outside the window.
function axisPlace(view, start, end) {
  if (!axisInside(view, start, end)) return null;
  const clipped = axisClipRange(view, start, end);
  const ratios = axisRatios(view, clipped.first, clipped.last);
  return {...clipped, ...ratios, continues: axisContinues(view, start, end)};
}

// --- #1814. Day-count windows on the same axis ---
//
// A day-count window is anchored, never end-pinioned the way the month windows are:
// the chosen day — or today inside the shown range, or the shown end without one —
// keeps floor((count-1)/2) days before it, so 7 days around 1/10 are 1/7〜1/13.
// Moving the window shifts both edges by exactly the count: the anchor day itself
// is not re-centered, so "next" from 1/7〜1/13 is 1/14〜1/20 even when the anchor
// stays the day it was.

// The day-count window around anchor: count inclusive calendar days, the anchor inside.
function axisDayWindow(anchor, count) {
  const from = shiftDay(anchor, -Math.floor((count - 1) / 2));
  return {from, to: shiftDay(from, count - 1)};
}

// Move any window by step*count days. Both edges move together; the width never changes.
const axisShiftWindow = (view, step, count) => ({from: shiftDay(view.from, step * count), to: shiftDay(view.to, step * count)});

// A window is valid only with both edges as calendar dates in order. Callers stop an
// invalid window before any coordinate calculation or read and keep the last valid one.
const axisValidWindow = view => !!(view && isDayValue(view.from) && isDayValue(view.to) && view.from <= view.to);

// Does the inclusive range outer fully contain the inclusive range inner?
const axisCovers = (outer, inner) => outer.from <= inner.from && outer.to >= inner.to;
