'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function createGas(grid) {
  const sheet = {
    getSheetId: () => 763170857,
    getName: () => 'Pursuit Channels New',
    getLastRow: () => grid.length,
    getLastColumn: () => grid[0].length,
    getRange(r, c, nr = 1, nc = 1) {
      return {
        getValues: () => Array.from({length: nr}, (_, i) =>
          Array.from({length: nc}, (_, j) => grid[r - 1 + i]?.[c - 1 + j] ?? '')),
        getValue() { return this.getValues()[0][0]; },
        getFormulas() { return this.getValues().map(row => row.map(
          value => typeof value === 'string' && value.startsWith('=') ? value : '')); },
        setNumberFormat() { return this; },
        setValue(value) { grid[r - 1][c - 1] = value; return this; },
      };
    },
  };
  const ctx = vm.createContext({SpreadsheetApp: {openById: () => ({getSheets: () => [sheet]})}});
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'PursuitMaps.gs'), 'utf8'), ctx);
  return ctx;
}

test('metadata fills only blank cells for the exact UID and resolved headers', () => {
  const grid = [['UID', 'Uploaded at', 'Author login', 'Notes'],
    ['a', '', '', 'note'], ['a', '', 'existing', 'keep'], ['b', '', '=A2', 'other']];
  const gas = createGas(grid);
  const result = gas.fillMxMetadata({updates: {
    a: {author: 'mapper', uploaded: '2024-03-01 12:00:00'}, b: {author: 'other'},
  }});
  assert.equal(result.filled, 3);
  assert.equal(grid[1][2], 'mapper');
  assert.equal(grid[2][2], 'existing');
  assert.equal(grid[3][2], '=A2');
  assert.equal(grid[1][3], 'note');
  assert.equal(grid[1][1], Date.parse('2024-03-01T12:00:00Z') / 86400000 + 25569);
});

test('metadata rejects invalid values and missing headers', () => {
  const gas = createGas([['UID', 'Uploaded at', 'Author login'], ['a', '', '']]);
  const result = gas.fillMxMetadata({updates: {a: {author: '=bad', uploaded: '2024-02-31 00:00:00'}}});
  assert.equal(result.filled, 0);
  assert.equal(result.errors.length, 2);
  assert.equal(createGas([['UID', 'Author login'], ['a', '']]).fillMxMetadata({}).status, 'error');
});
