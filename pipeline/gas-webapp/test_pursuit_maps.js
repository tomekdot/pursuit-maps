/**
 * Tests for pipeline/gas-webapp/PursuitMaps.gs
 * ============================================
 *
 * Runs the real Apps Script file in a Node vm sandbox with a tiny in-memory
 * SpreadsheetApp fake, so the column mapping, the write guards and the repair
 * are exercised exactly as they will run in Google Sheets.
 *
 *   node pipeline/gas-webapp/test_pursuit_maps.js
 */

'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const test = require('node:test');
const assert = require('node:assert/strict');

const GAS_PATH = path.join(__dirname, 'PursuitMaps.gs');
const SOURCE = fs.readFileSync(GAS_PATH, 'utf8');

const NEW_HEADER = [
  '#', 'Map name', 'Author login', 'Environment', 'Uploaded at', 'UID', 'MapType',
  'YN Rating', 'YN Votes', '5-Star Avg', '5-Star Total', 'Notes',
];
const OLD_HEADER = [
  '#', 'Map name', 'Author login', 'Environment', 'Uploaded at', 'UID', 'MapType',
  'Notes', 'YN Rating', 'YN Votes', '5-Star Avg', '5-Star Total',
];

// ── Fake SpreadsheetApp ──────────────────────────────────────────────────────

function makeSheet(rows, width) {
  const minWidth = width || 12;
  const grid = rows.map((r) => {
    const copy = r.slice();
    while (copy.length < minWidth) copy.push('');
    return copy;
  });

  const sheet = {
    grid,
    getName: () => 'Pursuit Channels New',
    getSheetId: () => 763170857,
    getLastRow: () => grid.length,
    getLastColumn: () => grid.reduce((max, r) => Math.max(max, r.length), 0),
    getRange(r, c, nr, nc) {
      const nRows = nr || 1;
      const nCols = nc || 1;
      return {
        getValues() {
          const out = [];
          for (let i = 0; i < nRows; i++) {
            const row = grid[r - 1 + i] || [];
            const vals = [];
            for (let j = 0; j < nCols; j++) {
              const v = row[c - 1 + j];
              vals.push(v === undefined ? '' : v);
            }
            out.push(vals);
          }
          return out;
        },
        setValues(values) {
          for (let i = 0; i < values.length; i++) {
            while (grid.length < r + i) grid.push(new Array(minWidth).fill(''));
            const row = grid[r - 1 + i];
            for (let j = 0; j < values[i].length; j++) {
              while (row.length < c - 1 + j) row.push('');
              row[c - 1 + j] = values[i][j];
            }
          }
          return this;
        },
        getFormulas() {
          return this.getValues().map((row) => row.map(
            (v) => (typeof v === 'string' && v.charAt(0) === '=' ? v : ''),
          ));
        },
        setFormulas(values) {
          return this.setValues(values);
        },
        getDisplayValues() {
          return this.getValues();
        },
        setValue(value) {
          return this.setValues([[value]]);
        },
        getValue() {
          return this.getValues()[0][0];
        },
        setNumberFormat() {
          return this;
        },
      };
    },
    getDataRange() {
      return this.getRange(1, 1, grid.length, this.getLastColumn());
    },
  };
  return sheet;
}

function loadGas(sheet) {
  const sandbox = {
    SpreadsheetApp: {
      openById: () => ({ getSheets: () => [sheet] }),
      getUi: () => ({
        createMenu: () => ({ addItem() { return this; }, addToUi() {} }),
        alert() {},
      }),
    },
    ContentService: {
      createTextOutput: (text) => ({ text, setMimeType() { return this; } }),
      MimeType: { JSON: 'json' },
    },
    Logger: console,
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox, { filename: 'PursuitMaps.gs' });
  return sandbox;
}

function mapRow(number, name, uid) {
  return [number, name, 'author', 'Stadium', '', uid, 'TrackMania\\PursuitArena'];
}

// ── Column mapping ───────────────────────────────────────────────────────────

test('getColumnMap resolves the current sheet layout H..K votes, L Notes', () => {
  const sheet = makeSheet([NEW_HEADER]);
  const gas = loadGas(sheet);
  const map = gas.getColumnMap(sheet);

  assert.equal(map.yn_rating, 8);
  assert.equal(map.yn_votes, 9);
  assert.equal(map.stars_avg, 10);
  assert.equal(map.stars_total, 11);
  assert.equal(map.notes, 12);
  assert.deepEqual(Array.from(map.missing), []);
});

test('getColumnMap follows reordered headers instead of hard-coded letters', () => {
  // A sheet where someone moved Notes to M and shifted votes one right.
  const header = NEW_HEADER.slice(0, 11).concat(['', 'Notes']);
  header[7] = 'YN Rating';
  header[8] = 'YN Votes';
  header[9] = '5-Star Avg';
  header[10] = '5-Star Total';
  const sheet = makeSheet([header]);
  const gas = loadGas(sheet);
  const map = gas.getColumnMap(sheet);

  assert.equal(map.notes, 13);
  assert.equal(map.yn_rating, 8);
});

test('getColumnMap understands header aliases like "5★ Avg"', () => {
  const header = NEW_HEADER.slice();
  header[9] = '5\u2605 Avg';
  header[10] = '5\u2605 Total';
  const sheet = makeSheet([header]);
  const gas = loadGas(sheet);
  const map = gas.getColumnMap(sheet);

  assert.equal(map.stars_avg, 10);
  assert.equal(map.stars_total, 11);
});

test('getColumnMap falls back to canonical positions and reports missing headers', () => {
  const sheet = makeSheet([['#', 'Map name']]);
  const gas = loadGas(sheet);
  const map = gas.getColumnMap(sheet);

  assert.equal(map.yn_rating, 8);
  assert.equal(map.notes, 12);
  assert.ok(map.missing.includes('YN Rating'));
  assert.ok(map.missing.includes('Notes'));
});

// ── updateVotes ──────────────────────────────────────────────────────────────

test('updateVotes writes ratings to H/J and counts to I/K, never into Notes (L)', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(1, 'Map A', 'uidA').concat(['', '', '', '', 'keep this note']),
  ]);
  const gas = loadGas(sheet);

  const result = gas.updateVotes({
    votes: {
      uidA: { yn_rating: '3.4/5', yn_votes: '110', stars_avg: '3.8/5', stars_total: '505' },
    },
    uid_to_row: {},
  });

  assert.equal(result.status, 'ok');
  assert.equal(result.rejected, 0);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['3.4/5', '110', '3.8/5', '505', 'keep this note']);
});

test('updateVotes uses headers when the sheet still has the old Notes-in-H layout', () => {
  const sheet = makeSheet([
    OLD_HEADER,
    mapRow(1, 'Map B', 'uidB').concat(['my note', '', '', '', '']),
  ]);
  const gas = loadGas(sheet);

  gas.updateVotes({
    votes: {
      uidB: { yn_rating: '0.0/5', yn_votes: '0', stars_avg: '4.2/5', stars_total: '44' },
    },
    uid_to_row: {},
  });

  // H (Notes) untouched, vote block written to I..L as those headers demand.
  assert.equal(sheet.grid[1][7], 'my note');
  assert.deepEqual(sheet.grid[1].slice(8, 12), ['0.0/5', '0', '4.2/5', '44']);
});

test('updateVotes rejects a rating in a vote-count column and writes nothing for that row', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(1, 'Map A', 'uidA').concat(['', '', '', '', 'note']),
  ]);
  const gas = loadGas(sheet);
  const before = sheet.grid.map((r) => r.slice());

  const result = gas.updateVotes({
    votes: {
      // yn_votes holds a rating, stars_total holds a rating: both must be refused
      uidA: { yn_rating: '3.4/5', yn_votes: '3.4/5', stars_avg: '3.8/5', stars_total: '3.8/5' },
    },
    uid_to_row: {},
  });

  assert.equal(result.rejected, 1);
  assert.equal(result.updated, 0);
  assert.equal(result.changed, 0);
  assert.equal(result.errors.length, 1);
  assert.match(result.errors[0], /yn_votes/);
  assert.match(result.errors[0], /stars_total/);
  assert.deepEqual(sheet.grid, before);
});

test('updateVotes rejects a count in a rating column and a bare number in place of a rating', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(1, 'Map A', 'uidA').concat(['', '', '', '', '']),
  ]);
  const gas = loadGas(sheet);
  const before = sheet.grid.map((r) => r.slice());

  const result = gas.updateVotes({
    votes: {
      uidA: { yn_rating: '110', yn_votes: '110', stars_avg: '3.8', stars_total: '505' },
    },
    uid_to_row: {},
  });

  assert.equal(result.rejected, 1);
  assert.match(result.errors[0], /yn_rating/);
  assert.match(result.errors[0], /stars_avg/);
  assert.deepEqual(sheet.grid, before);
});

test('updateVotes dry_run reports changes without writing', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(1, 'Map A', 'uidA').concat(['', '', '', '', '']),
  ]);
  const gas = loadGas(sheet);

  const result = gas.updateVotes({
    votes: { uidA: { yn_rating: '3.4/5', yn_votes: '110', stars_avg: '3.8/5', stars_total: '505' } },
    uid_to_row: {},
    dry_run: true,
  });

  assert.equal(result.dryRun, true);
  assert.equal(result.changed, 4);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['', '', '', '', '']);
});

test('updateVotes only rewrites cells whose value actually changed', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(1, 'Map A', 'uidA').concat(['2.7/5', '140', '3.4/5', '103', '']),
  ]);
  const gas = loadGas(sheet);

  const result = gas.updateVotes({
    votes: { uidA: { yn_rating: '2.7/5', yn_votes: '140', stars_avg: '3.4/5', stars_total: '104' } },
    uid_to_row: {},
  });

  assert.equal(result.changed, 1);
  assert.equal(sheet.grid[1][10], '104');
  assert.equal(sheet.grid[1][11], ''); // Notes still untouched
});

// ── fixShiftedColumns ────────────────────────────────────────────────────────

function shiftedSheet() {
  return makeSheet([
    NEW_HEADER,
    // legacy row: H empty, I..L hold rating, count, avg, total
    mapRow(2, 'Pursuit - Air Show', 'uid1').concat(['', '2.7/5', '140', '3.4/5', '103']),
    // legacy row where 5-Star Total overwrote... no: a real text note survived in L
    mapRow(3, 'Pursuit - Southern Mountains', 'uid2').concat(['', '3.4/5', '110', '3.8/5', 'no OffZone wall']),
    // already aligned row
    mapRow(4, 'Pursuit - Fine', 'uid3').concat(['1.5/5', '5', '2.5/5', '10', 'already ok']),
    // unrecognisable row (live sheet row 115 shape)
    mapRow(5, 'Pursuit - Abandoned Playground', 'uid4').concat([0, '0', '', '86', '']),
    // untouched empty row
    mapRow(6, 'Pursuit - Empty', 'uid5').concat(['', '', '', '', '']),
  ]);
}

test('fixShiftedColumns dry run reports the plan and writes nothing', () => {
  const sheet = shiftedSheet();
  const before = sheet.grid.map((r) => r.slice());
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns({ dry_run: true });

  assert.equal(report.dryRun, true);
  assert.equal(report.shifted, 2);
  assert.equal(report.notesPreserved, 1);
  assert.equal(report.unrecognised, 1);
  assert.deepEqual(Array.from(report.unrecognisedRows), [5]);
  assert.deepEqual(sheet.grid, before);
});

test('fixShiftedColumns moves the vote block one column left and clears L', () => {
  const sheet = shiftedSheet();
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns({ dry_run: false });

  assert.equal(report.shifted, 2);
  assert.equal(report.notesCleared, 1); // row 2 had its 5-Star Total in L

  // row 2 (idx 1): H..K correct, L cleared
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['2.7/5', '140', '3.4/5', '103', '']);
  // row 3 (idx 2): real note preserved in L, K left for the votes refresh
  assert.deepEqual(sheet.grid[2].slice(7, 12), ['3.4/5', '110', '3.8/5', '', 'no OffZone wall']);
  // row 4 (idx 3): untouched
  assert.deepEqual(sheet.grid[3].slice(7, 12), ['1.5/5', '5', '2.5/5', '10', 'already ok']);
  // row 5 (idx 4): unrecognised, untouched
  assert.deepEqual(sheet.grid[4].slice(7, 12), [0, '0', '', '86', '']);
  // row 6 (idx 5): untouched
  assert.deepEqual(sheet.grid[5].slice(7, 12), ['', '', '', '', '']);
});

test('fixShiftedColumns is idempotent: second run changes nothing', () => {
  const sheet = shiftedSheet();
  const gas = loadGas(sheet);
  gas.fixShiftedColumns({ dry_run: false });
  const afterFirst = sheet.grid.map((r) => r.slice());

  const second = gas.fixShiftedColumns({ dry_run: false });

  assert.equal(second.shifted, 0);
  assert.equal(second.changes, 0);
  assert.deepEqual(sheet.grid, afterFirst);
});

test('fixShiftedColumns can be called from the menu with no arguments (applies)', () => {
  const sheet = shiftedSheet();
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns();

  assert.equal(report.dryRun, false);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['2.7/5', '140', '3.4/5', '103', '']);
});

test('fixShiftedColumns never eats a text note to fill 5-Star Total', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(2, 'M', 'u').concat(['', '3.4/5', '110', '3.8/5', 'no OffZone wall']),
  ]);
  const gas = loadGas(sheet);

  gas.fixShiftedColumns({ dry_run: false });

  assert.equal(sheet.grid[1][11], 'no OffZone wall');
  assert.equal(sheet.grid[1][10], ''); // votes refresh will refill K
  assert.equal(sheet.grid[1][7], '3.4/5');
});

test('fixShiftedColumns also repairs rows with a stray count in H (live sheet pattern)', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(2, 'Pursuit - Open Air', 'u1').concat(['0', '0.0/5', '0', '4.0/5', '50']),
    mapRow(3, 'Pursuit - Islands', 'u2').concat(['0', '0.0/5', 0, '3.5/5', 55]),
  ]);
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns({ dry_run: false });

  assert.equal(report.shifted, 2);
  assert.equal(report.notesPreserved, 0);
  assert.equal(report.unrecognised, 0);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['0.0/5', '0', '4.0/5', '50', '']);
  assert.deepEqual(sheet.grid[2].slice(7, 12), ['0.0/5', 0, '3.5/5', 55, '']);
});

test('fixShiftedColumns moves an old-layout note from H to L instead of dropping it', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    // first layout: H = Notes (text), I..L = rating, count, rating, count
    mapRow(2, 'Old row', 'u1').concat(['no OffZone wall', '3.4/5', '110', '3.8/5', '505']),
    mapRow(3, 'Old row 2', 'u2').concat(['keep me', '0.0/5', '0', '3.2/5', '']),
  ]);
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns({ dry_run: false });

  assert.equal(report.shifted, 2);
  assert.equal(report.notesPreserved, 2);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['3.4/5', '110', '3.8/5', '505', 'no OffZone wall']);
  assert.deepEqual(sheet.grid[2].slice(7, 12), ['0.0/5', '0', '3.2/5', '', 'keep me']);
});

test('fixShiftedColumns completes a half-repaired row (H rating, I..L shifted)', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    // H already holds the rating, I..L still hold the old shifted block
    mapRow(2, 'Pursuit - bowl', 'u1').concat(['0.0/5', '0.0/5', 0, '3.2/5', 30]),
    mapRow(3, 'Pursuit - Note', 'u2').concat(['3.4/5', '3.4/5', 504, '3.5/5', 'no OffZone wall']),
  ]);
  const gas = loadGas(sheet);

  const report = gas.fixShiftedColumns({ dry_run: false });

  assert.equal(report.shifted, 2);
  assert.equal(report.notesCleared, 1);
  assert.equal(report.notesPreserved, 1);
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['0.0/5', 0, '3.2/5', 30, '']);
  assert.deepEqual(sheet.grid[2].slice(7, 12), ['3.4/5', 504, '3.5/5', '', 'no OffZone wall']);
});

// ── Notes column, checked separately ─────────────────────────────────────────

test('checkNotesColumn reports counts and ratings in Notes independently of the vote block', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(2, 'A', 'u1').concat(['2.0/5', '10', '3.0/5', '50', 30]),        // leftover count
    mapRow(3, 'B', 'u2').concat(['2.0/5', '10', '3.0/5', '50', '3.4/5']),   // rating-shaped
    mapRow(4, 'C', 'u3').concat(['2.0/5', '10', '3.0/5', '50', 'real note']),
    mapRow(5, 'D', 'u4').concat(['', '', '', '', '']),
  ]);
  const gas = loadGas(sheet);

  const result = gas.checkNotesColumn();

  assert.equal(result.column, 'L');
  assert.equal(result.textNotes, 1);
  assert.equal(result.numericNotes, 1);
  assert.equal(result.ratingNotes, 1);
  assert.equal(result.problemCount, 2);
  assert.match(result.problems[0], /R2: Notes=30 looks like count/);
  assert.match(result.problems[1], /R3: Notes="3\.4\/5" looks like rating/);
});

test('checkNotesColumn reads the Notes column its header points at', () => {
  // Old layout: Notes is H, so only H is inspected.
  const sheet = makeSheet([
    OLD_HEADER,
    mapRow(2, 'A', 'u1').concat(['real note', '2.0/5', '10', '3.0/5', '50']),
    mapRow(3, 'B', 'u2').concat([77, '2.0/5', '10', '3.0/5', '50']),
  ]);
  const gas = loadGas(sheet);

  const result = gas.checkNotesColumn();

  assert.equal(result.column, 'H');
  assert.equal(result.textNotes, 1);
  assert.equal(result.numericNotes, 1);
  assert.equal(result.ratingNotes, 0);
});

test('fixNotesColumn clears only vote counts, leaves ratings for review and text untouched', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(2, 'A', 'u1').concat(['2.0/5', '10', '3.0/5', '50', 30]),
    mapRow(3, 'B', 'u2').concat(['2.0/5', '10', '3.0/5', '50', '3.4/5']),
    mapRow(4, 'C', 'u3').concat(['2.0/5', '10', '3.0/5', '50', 'real note']),
  ]);
  const gas = loadGas(sheet);

  const report = gas.fixNotesColumn({ dry_run: false });

  assert.equal(report.cleared, 1);
  assert.equal(report.leftForReview, 1);
  assert.equal(report.textNotes, 1);
  assert.equal(sheet.grid[1][11], '');
  assert.equal(sheet.grid[2][11], '3.4/5'); // ambiguous -> untouched
  assert.equal(sheet.grid[3][11], 'real note');
  // vote block untouched
  assert.deepEqual(sheet.grid[1].slice(7, 11), ['2.0/5', '10', '3.0/5', '50']);
});

test('fixNotesColumn dry run only reports', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    mapRow(2, 'A', 'u1').concat(['2.0/5', '10', '3.0/5', '50', 30]),
  ]);
  const gas = loadGas(sheet);

  const report = gas.fixNotesColumn({ dry_run: true });

  assert.equal(report.cleared, 1);
  assert.equal(sheet.grid[1][11], 30);
});

// ── checkVoteColumns ─────────────────────────────────────────────────────────

test('checkVoteColumns flags legacy shifted rows', () => {
  const sheet = shiftedSheet();
  const gas = loadGas(sheet);

  const result = gas.checkVoteColumns();

  assert.equal(result.legacyRows, 2);
  // two legacy rows + one unrecognisable row that the votes refresh will fix
  assert.equal(result.problemCount, 3);
  assert.match(result.problems[0], /R2/);
  assert.match(result.problems[1], /R3/);
});

test('checkVoteColumns is clean after the repair', () => {
  const sheet = shiftedSheet();
  const gas = loadGas(sheet);
  gas.fixShiftedColumns({ dry_run: false });

  const result = gas.checkVoteColumns();

  assert.equal(result.legacyRows, 0);
  // Only the deliberately unrecognisable row 5 remains reported
  assert.equal(result.problemCount, 1);
  assert.match(result.problems[0], /R5/);
});

// ── performSync ──────────────────────────────────────────────────────────────

test('performSync writes a new map into A..G and its notes into L (not H)', () => {
  const sheet = makeSheet([NEW_HEADER]);
  const gas = loadGas(sheet);

  const result = gas.performSync({
    maps: [{
      uid: 'uidNew', name: 'Pursuit - New', author: 'someone', env: 'Valley',
      uploaded: '2024-01-02 03:04:05', maptype: 'TrackMania\\PursuitArena', notes: 'hello note',
    }],
    existing: {},
  });

  assert.equal(result.newRowsAdded, 1);
  const row = sheet.grid[1];
  assert.equal(row[0], 1);
  assert.equal(row[1], 'Pursuit - New');
  assert.equal(row[5], 'uidNew');
  assert.equal(row[6], 'TrackMania\\PursuitArena');
  assert.deepEqual(row.slice(7, 11), ['', '', '', '']); // vote block untouched
  assert.equal(row[11], 'hello note');                   // Notes in L, not H
});

﻿test('performSync clears stale MX URL / MX Status on newly added rows', () => {
  const header = NEW_HEADER.concat(['MX URL', 'MX Status']);
  const sheet = makeSheet([
    header,
    mapRow(1, 'Previous Map', 'uid-old').concat(['', '', '', '', '',
      '=HYPERLINK("https://tm.mania.exchange/mapshow/267804","MX 267804")', 'public',
    ]),
    mapRow(2, 'New Map', '').concat(['', '', '', '', '',
      '=HYPERLINK("https://tm.mania.exchange/mapshow/267804","MX 267804")', 'public',
    ]),
  ]);
  // Simulate the append target already holding copied MX cells (lastRow reports
  // only the previous data row, as when Sheets fills formulas down on append).
  sheet.getLastRow = () => 2;
  const gas = loadGas(sheet);

  const result = gas.performSync({
    maps: [{
      uid: 'uid-new', name: 'New Map', author: 'someone', env: 'Stadium',
      uploaded: '2024-01-02 03:04:05', maptype: 'TrackMania\\PursuitArena', notes: '',
    }],
    existing: {},
  });

  assert.equal(result.newRowsAdded, 1);
  const row = sheet.grid[2];
  assert.equal(row[5], 'uid-new');
  assert.equal(row[12], '');
  assert.equal(row[13], '');
  // The previous row keeps its link untouched.
  assert.equal(sheet.grid[1][12],
    '=HYPERLINK("https://tm.mania.exchange/mapshow/267804","MX 267804")');
  assert.equal(sheet.grid[1][13], 'public');
});

test('performSync fills existing rows using header-resolved data columns', () => {
  const sheet = makeSheet([
    NEW_HEADER,
    [1, '', '', '', '', 'uidX', '', '0.0/5', '0', '3.9/5', '31', 'note'],
  ]);
  const gas = loadGas(sheet);

  gas.performSync({
    maps: [],
    existing: { uidX: { row: 2, fill: { C: 'authorX', D: 'Stadium', G: 'TrackMania\\PursuitArena' } } },
  });

  assert.equal(sheet.grid[1][2], 'authorX');
  assert.equal(sheet.grid[1][3], 'Stadium');
  assert.equal(sheet.grid[1][6], 'TrackMania\\PursuitArena');
  assert.deepEqual(sheet.grid[1].slice(7, 12), ['0.0/5', '0', '3.9/5', '31', 'note']);
});

// ── addHeaders ───────────────────────────────────────────────────────────────

test('addHeaders only adds missing headers and keeps existing ones', () => {
  const sheet = makeSheet([
    ['#', 'Map name', 'Author login', 'Environment', 'Uploaded at', 'UID', 'MapType', '', '', '', '', ''],
  ]);
  const gas = loadGas(sheet);

  const result = gas.addHeaders();

  assert.deepEqual(Array.from(result.written), ['YN Rating', 'YN Votes', '5-Star Avg', '5-Star Total', 'Notes']);
  assert.deepEqual(sheet.grid[0].slice(7, 12), ['YN Rating', 'YN Votes', '5-Star Avg', '5-Star Total', 'Notes']);
});

test('addHeaders does not duplicate headers that already exist', () => {
  const sheet = makeSheet([NEW_HEADER.slice()]);
  const gas = loadGas(sheet);

  const result = gas.addHeaders();

  assert.deepEqual(Array.from(result.written), []);
  assert.deepEqual(sheet.grid[0], NEW_HEADER);
});

// �� MX links ����������������������������������������������������������������

test('updateMxLinks adds MX URL / MX Status headers and writes links by UID', () => {
  const sheet = makeSheet([
    NEW_HEADER.slice(),
    mapRow(1, 'Map One', 'uid-one'),
    mapRow(2, 'Map Two', 'uid-two'),
  ]);
  const gas = loadGas(sheet);

  const result = gas.updateMxLinks({
    links: {
      'uid-one': { url: 'https://tm.mania.exchange/mapshow/11', status: 'public' },
      'uid-two': { url: '', status: 'not found' },
    },
  });

  assert.equal(result.status, 'ok');
  assert.equal(result.updated, 2);
  assert.equal(result.columns.mx_url, 13);
  assert.equal(result.columns.mx_status, 14);
  assert.equal(sheet.grid[0][12], 'MX URL');
  assert.equal(sheet.grid[0][13], 'MX Status');
  assert.equal(sheet.grid[1][12], '=HYPERLINK("https://tm.mania.exchange/mapshow/11","MX 11")');
  assert.equal(sheet.grid[1][13], 'public');
  assert.equal(sheet.grid[2][12], '');
  assert.equal(sheet.grid[2][13], 'not found');
});

test('updateMxLinks matches rows by UID, not position, and keeps other rows', () => {
  const sheet = makeSheet([
    NEW_HEADER.slice(),
    mapRow(1, 'Map One', 'uid-one'),
    mapRow(2, 'Map Two', 'uid-two'),
  ]);
  sheet.grid[2][12] = '=HYPERLINK("https://tm.mania.exchange/mapshow/22","MX 22")';
  sheet.grid[2][13] = 'public';
  const gas = loadGas(sheet);

  gas.updateMxLinks({ links: { 'uid-one': { url: '', status: 'not found' } } });

  assert.equal(sheet.grid[1][12], '');
  assert.equal(sheet.grid[1][13], 'not found');
  assert.equal(sheet.grid[2][12], '=HYPERLINK("https://tm.mania.exchange/mapshow/22","MX 22")');
  assert.equal(sheet.grid[2][13], 'public');
});
