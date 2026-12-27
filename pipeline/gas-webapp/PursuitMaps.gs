/**
 * Pursuit Maps - Google Apps Script Web App
 * ===========================================
 *
 * INSTALL (once):
 * 1. Open Sheet → Extensions → Apps Script
 * 2. Paste this entire code
 * 3. Save (Ctrl+S)
 * 4. Deploy → New deployment
 *    - Type: Web app
 *    - Execute as: Me
 *    - Who has access: Anyone (or Anyone with link)
 * 5. Click "Deploy"
 * 6. Copy the URL shown under "Web app URL"
 * 7. Paste URL into:
 *    - Local: write in URL=... below
 *    - GitHub: add as secret GAS_WEBAPP_URL
 *
 * USAGE:
 * - Manually: open browser and visit URL with parameter ?action=sync
 * - Local: python3 gas_runner.py
 * - GitHub Actions: automatically at 5:00 UTC
 *
 * COLUMN LAYOUT
 * -------------
 * The header row (row 1) is authoritative. Every writer resolves its target
 * column from the header labels via getColumnMap(), so inserting, deleting or
 * reordering a column can never shift the vote values again. Current layout:
 *
 *   A #  B Map name  C Author login  D Environment  E Uploaded at  F UID
 *   G MapType  H YN Rating  I YN Votes  J 5-Star Avg  K 5-Star Total  L Notes
 *
 * Shape contract (enforced before writing, see classifyCell):
 *   YN Rating / 5-Star Avg   -> "N.N/5"
 *   YN Votes  / 5-Star Total -> integer vote count
 *   Notes                    -> free text, never a count and never a rating
 */

var SHEET_ID = '1PwcF1PXHnYhyE23-VPqHewkD_lcNMPIg7LXDN_NaVHQ';
var SHEET_GID = 763170857;
var SHEET_NAME = '';

// Canonical layout, used only as a fallback when a header is missing.
var CANONICAL_COLUMNS = [
  ['num', '#'],
  ['name', 'Map name'],
  ['author', 'Author login'],
  ['env', 'Environment'],
  ['uploaded', 'Uploaded at'],
  ['uid', 'UID'],
  ['maptype', 'MapType'],
  ['yn_rating', 'YN Rating'],
  ['yn_votes', 'YN Votes'],
  ['stars_avg', '5-Star Avg'],
  ['stars_total', '5-Star Total'],
  ['notes', 'Notes']
];

var VOTE_FIELDS = ['yn_rating', 'yn_votes', 'stars_avg', 'stars_total'];
var REPAIR_FIELDS = ['yn_rating', 'yn_votes', 'stars_avg', 'stars_total', 'notes'];

var RATING_RE = /^\d{1,2}(?:[.,]\d+)?\s*\/\s*5$/;
var COUNT_RE = /^\d+(?:\.0+)?$/;

var EXPECTED_KIND = {
  yn_rating: 'rating',
  yn_votes: 'count',
  stars_avg: 'rating',
  stars_total: 'count',
  notes: 'text'
};

/**
 * Normalise a header label to a comparable key ('5-Star Avg' -> '5staravg').
 */
function normaliseHeader(label) {
  var s = String(label === null || label === undefined ? '' : label).trim().toLowerCase();
  if (s.charAt(0) === '#') return 'num';
  return s.replace(/[^a-z0-9]+/g, '');
}

var HEADER_ALIASES = (function () {
  var aliases = {
    num: ['#', 'num', 'no', 'nr', 'row', 'index', 'number'],
    name: ['Map name', 'Name', 'Map', 'Title'],
    author: ['Author login', 'Author', 'Creator', 'Mapper'],
    env: ['Environment', 'Env'],
    uploaded: ['Uploaded at', 'Uploaded', 'Upload date'],
    uid: ['UID', 'Map UID'],
    maptype: ['MapType', 'Map type', 'Type'],
    yn_rating: ['YN Rating', 'Yes/No Rating', 'YN'],
    yn_votes: ['YN Votes', 'Yes/No Votes', 'YN Vote Count'],
    stars_avg: ['5-Star Avg', '5 Star Avg', '5-Star Average', '5 Star Average', '5\u2605 Avg'],
    stars_total: ['5-Star Total', '5 Star Total', '5-Star Votes', '5 Star Votes', '5\u2605 Total'],
    notes: ['Notes', 'Note', 'Comments', 'Comment'],
    mx_url: ['MX URL', 'MX Link', 'ManiaExchange Link', 'MX'],
    mx_status: ['MX Status', 'MX Visibility', 'MX State']
  };
  var map = {};
  for (var field in aliases) {
    if (!aliases.hasOwnProperty(field)) continue;
    for (var i = 0; i < aliases[field].length; i++) {
      map[normaliseHeader(aliases[field][i])] = field;
    }
  }
  return map;
})();

/**
 * Handle HTTP GET requests
 */
function doGet(e) {
  if (!e || !e.parameter) {
    return ContentService.createTextOutput(JSON.stringify({
      status: 'ok',
      message: 'Pursuit Maps GAS is alive. Use POST with JSON body.'
    })).setMimeType(ContentService.MimeType.JSON);
  }
  var action = e.parameter.action || 'ping';

  if (action === 'ping') {
    var ss = SpreadsheetApp.openById(SHEET_ID);
    var sheet = getSheet(ss);
    var map = getColumnMap(sheet);
    return ContentService.createTextOutput(JSON.stringify({
      status: 'ok',
      sheet: sheet.getName(),
      rows: sheet.getLastRow(),
      columns: map,
      missingHeaders: map.missing,
      voteProblems: checkVoteColumns().problems,
      notesReport: (function () {
        var n = checkNotesColumn();
        return { column: n.column, problemCount: n.problemCount, textNotes: n.textNotes };
      })()
    })).setMimeType(ContentService.MimeType.JSON);
  }

  if (action === 'sync') {
    var payload = e.parameter.data;
    if (!payload) {
      return ContentService.createTextOutput(JSON.stringify({
        status: 'error',
        message: 'Missing data parameter'
      })).setMimeType(ContentService.MimeType.JSON);
    }
    var data;
    try {
      data = JSON.parse(decodeURIComponent(payload));
    } catch(err) {
      return ContentService.createTextOutput(JSON.stringify({
        status: 'error',
        message: 'Invalid JSON: ' + err.message
      })).setMimeType(ContentService.MimeType.JSON);
    }
    var result = performSync(data);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === 'votes') {
    var payload = e.parameter.data;
    var data;
    try {
      data = JSON.parse(decodeURIComponent(payload));
    } catch(err) {
      return ContentService.createTextOutput(JSON.stringify({
        status: 'error',
        message: 'Invalid JSON: ' + err.message
      })).setMimeType(ContentService.MimeType.JSON);
    }
    var result = updateVotes(data);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  return ContentService.createTextOutput(JSON.stringify({
    status: 'error',
    message: 'Unknown action: ' + action
  })).setMimeType(ContentService.MimeType.JSON);
}

/**
 * Handle HTTP POST requests (preferred for large data)
 */
function doPost(e) {
  var payload;
  try {
    if (!e || !e.postData || !e.postData.contents) {
      return ContentService.createTextOutput(JSON.stringify({
        status: 'error',
        message: 'No POST data received'
      })).setMimeType(ContentService.MimeType.JSON);
    }
    payload = JSON.parse(e.postData.contents);
  } catch(err) {
    return ContentService.createTextOutput(JSON.stringify({
      status: 'error',
      message: 'Invalid JSON: ' + err.message
    })).setMimeType(ContentService.MimeType.JSON);
  }

  var action = payload.action || 'sync';
  var result;

  if (action === 'sync') {
    result = performSync(payload);
    // Renumber column A after sync (sequential, no upload-date sort)
    var sortResult = renumberColumnA();
    result.renumberAfterSync = sortResult;
  } else if (action === 'votes') {
    result = updateVotes(payload);
  } else if (action === 'mx_links') {
    result = updateMxLinks(payload);
  } else if (action === 'mx_metadata') {
    result = fillMxMetadata(payload);
  } else if (action === 'setup') {
    result = addHeaders();
  } else if (action === 'sort' || action === 'renumber') {
    result = renumberColumnA();
  } else if (action === 'fix_columns' || action === 'repair_votes') {
    result = fixShiftedColumns(payload);
  } else if (action === 'check_columns') {
    result = checkVoteColumns();
  } else if (action === 'check_notes') {
    result = checkNotesColumn();
  } else if (action === 'fix_notes') {
    result = fixNotesColumn(payload);
  } else {
    result = { status: 'error', message: 'Unknown action: ' + action };
  }

  return ContentService.createTextOutput(JSON.stringify(result))
    .setMimeType(ContentService.MimeType.JSON);
}

/**
 * Fill only empty author and upload cells for matching UIDs.
 * The client supplies metadata obtained from an exact MX UID lookup.
 */
function fillMxMetadata(payload) {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  if (!sheet || sheet.getSheetId() != SHEET_GID) {
    return { status: 'error', errors: ['Target sheet not found'] };
  }
  var columns = getColumnMap(sheet);
  var required = ['uid', 'author', 'uploaded'];
  var headers = sheet.getRange(1, 1, 1, columns.totalCols).getValues()[0];
  for (var k = 0; k < required.length; k++) {
    var count = 0;
    for (var c = 0; c < headers.length; c++) {
      if (HEADER_ALIASES[normaliseHeader(headers[c])] === required[k]) count++;
    }
    if (count !== 1) return { status: 'error', errors: ['Invalid header: ' + required[k]] };
  }
  var updates = payload.updates || {};
  var lastRow = sheet.getLastRow();
  var filled = 0;
  var errors = [];
  if (lastRow < 2) return { status: 'ok', filled: 0, errors: [] };
  var uids = sheet.getRange(2, columns.uid, lastRow - 1, 1).getValues();
  for (var i = 0; i < uids.length; i++) {
    var uid = String(uids[i][0] || '').trim();
    if (!uid || !Object.prototype.hasOwnProperty.call(updates, uid)) continue;
    var fields = updates[uid] || {};
    for (var f = 0; f < 2; f++) {
      var field = f === 0 ? 'author' : 'uploaded';
      if (!Object.prototype.hasOwnProperty.call(fields, field)) continue;
      var value = fields[field];
      var serial;
      if (field === 'author') {
        if (typeof value !== 'string' || !/^[A-Za-z0-9_.-]+$/.test(value)) {
          errors.push('Invalid author for ' + uid);
          continue;
        }
      } else {
        if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(value)) {
          errors.push('Invalid upload date for ' + uid);
          continue;
        }
        var iso = value.replace(' ', 'T');
        var ms = Date.parse(iso + 'Z');
        if (!isFinite(ms) || new Date(ms).toISOString().slice(0, 19) !== iso) {
          errors.push('Invalid upload date for ' + uid);
          continue;
        }
        serial = ms / 86400000 + 25569;
      }
      try {
        var row = i + 2;
        // Recheck identity and the destination immediately before writing.
        if (String(sheet.getRange(row, columns.uid).getValue() || '').trim() !== uid) continue;
        var cell = sheet.getRange(row, columns[field]);
        if (cell.getValue() !== '' || cell.getFormulas()[0][0]) continue;
        if (field === 'uploaded') {
          cell.setNumberFormat('yyyy-mm-dd hh:mm:ss').setValue(serial);
        } else {
          cell.setValue(value);
        }
        filled++;
      } catch (e) {
        errors.push('Failed R' + (i + 2) + ' ' + field + ': ' + e.message);
      }
    }
  }
  return { status: 'ok', filled: filled, errors: errors };
}

/**
 * Restore the legacy open hook so existing triggers do not fail.
 */
function onOpen(e) {
  var ui = SpreadsheetApp.getUi();
  ui.createMenu('Pursuit Maps')
    .addItem('Setup headers', 'addHeaders')
    .addItem('Fix shifted YN/5-Star columns', 'fixShiftedColumns')
    .addItem('Check vote columns', 'showVoteColumnReport')
    .addItem('Check Notes column', 'showNotesColumnReport')
    .addItem('Fix Notes column only', 'fixNotesColumn')
    .addItem('Sort by Uploaded At', 'sortSheetByUploaded')
    .addToUi();
}

function onInstall(e) {
  onOpen(e);
}

/**
 * Get the target sheet by GID
 */
function getSheet(ss) {
  var sheets = ss.getSheets();
  for (var i = 0; i < sheets.length; i++) {
    if (sheets[i].getSheetId() == SHEET_GID) {
      SHEET_NAME = sheets[i].getName();
      return sheets[i];
    }
  }
  // fallback: try by name
  try {
    SHEET_NAME = 'Pursuit Channels New';
    return ss.getSheetByName(SHEET_NAME);
  } catch(e) {
    return sheets[0];
  }
}

/**
 * Read row 1 and return 1-based column numbers for every logical field.
 *
 * Header labels win. Only headers that are missing fall back to the canonical
 * position, and their labels are reported in `missing` so a caller can warn.
 */
function getColumnMap(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), CANONICAL_COLUMNS.length);
  var headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0];

  var map = { totalCols: lastCol };
  for (var i = 0; i < CANONICAL_COLUMNS.length; i++) {
    map[CANONICAL_COLUMNS[i][0]] = i + 1;
  }

  var missing = [];
  var seen = {};
  for (var c = 0; c < headers.length; c++) {
    var field = HEADER_ALIASES[normaliseHeader(headers[c])];
    if (!field || seen[field]) continue;
    seen[field] = true;
    map[field] = c + 1;
  }
  for (var j = 0; j < CANONICAL_COLUMNS.length; j++) {
    if (!seen[CANONICAL_COLUMNS[j][0]]) missing.push(CANONICAL_COLUMNS[j][1]);
  }
  map.missing = missing;
  return map;
}

/**
 * Classify a cell value: 'empty' | 'rating' | 'count' | 'text'.
 */
function classifyCell(value) {
  if (value === null || value === undefined) return 'empty';
  if (typeof value === 'boolean') return 'text';
  if (typeof value === 'number') {
    return (isFinite(value) && Math.floor(value) === value) ? 'count' : 'text';
  }
  var s = String(value).trim();
  if (!s) return 'empty';
  if (RATING_RE.test(s)) return 'rating';
  if (COUNT_RE.test(s)) return 'count';
  return 'text';
}

/**
 * Shape problems for one vote block, e.g.
 * ["yn_votes='3.4/5' looks like rating, expected count"].
 */
function rowProblems(values) {
  var problems = [];
  for (var i = 0; i < REPAIR_FIELDS.length; i++) {
    var field = REPAIR_FIELDS[i];
    if (!values.hasOwnProperty(field)) continue;
    var kind = classifyCell(values[field]);
    if (kind === 'empty' || kind === EXPECTED_KIND[field]) continue;
    problems.push(field + '=' + JSON.stringify(values[field]) +
                  ' looks like ' + kind + ', expected ' + EXPECTED_KIND[field]);
  }
  return problems;
}

/**
 * Main sync: add new rows + fill empty cells
 *
 * Expected payload:
 * {
 *   "action": "sync",
 *   "maps": [
 *     { "uid": "...", "name": "...", "author": "...", "env": "...",
 *       "uploaded": "...", "maptype": "...", "notes": "..." }
 *   ],
 *   "existing": {
 *     "UID": { "row": 5, "fill": { "C": "author", "D": "Valley" } }
 *   }
 * }
 */
function performSync(payload) {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var newMaps = payload.maps || [];
  var existing = payload.existing || {};

  var lastRow = sheet.getLastRow();
  var added = 0;
  var filled = 0;
  var errors = [];

  // 1. Add new rows. Only the static data block A..G is written, so the vote
  //    columns and Notes are never touched by an insert (Notes is written
  //    separately, into the column its header points at).
  if (newMaps.length > 0) {
    var startRow = lastRow + 1;
    var numRows = newMaps.length;
    var values = [];

    for (var i = 0; i < newMaps.length; i++) {
      var m = newMaps[i];
      values.push([
        startRow + i - lastRow,  // row number
        m.name || '',
        m.author || '',
        m.env || '',
        m.uploaded || '',
        m.uid || '',
        m.maptype || ''
      ]);
    }

    try {
      var range = sheet.getRange(startRow, 1, numRows, 7);
      range.setValues(values);
      // Set column E format to datetime so Sheets treats it as Date
      sheet.getRange(startRow, 5, numRows, 1)
           .setNumberFormat('yyyy-mm-dd hh:mm:ss');
      added = numRows;
    } catch(e) {
      errors.push('Failed to add rows: ' + e.message);
    }

    // Notes for brand-new rows go to the header-resolved Notes column.
    for (var n = 0; n < newMaps.length; n++) {
      var notes = newMaps[n].notes;
      if (notes === undefined || notes === null || notes === '') continue;
      try {
        sheet.getRange(startRow + n, colMap.notes).setValue(notes);
      } catch(e) {
        errors.push('Failed to write notes R' + (startRow + n) + ': ' + e.message);
      }
    }

    // Clear any copied or pre-filled MX cells on the new rows so a new map
    // never inherits the previous row's link/status; mx-links fills them next.
    var mxCols = [colMap.mx_url, colMap.mx_status];
    for (var mc = 0; mc < mxCols.length; mc++) {
      if (!mxCols[mc]) continue;
      for (var mr = 0; mr < newMaps.length; mr++) {
        try {
          sheet.getRange(startRow + mr, mxCols[mc]).setValue('');
        } catch(e) {
          errors.push('Failed to clear MX cell R' + (startRow + mr) + ': ' + e.message);
        }
      }
    }
  }

  // 2. Fill empty cells in existing rows
  var fieldByLetter = { B: 'name', C: 'author', D: 'env', E: 'uploaded', G: 'maptype' };
  var cellUpdates = [];
  for (var uid in existing) {
    if (!existing.hasOwnProperty(uid)) continue;
    var info = existing[uid];
    var row = info.row;
    var fill = info.fill || {};

    for (var col in fill) {
      if (!fill.hasOwnProperty(col)) continue;
      var colNum = fieldByLetter[col]
        ? colMap[fieldByLetter[col]]
        : (col.charCodeAt(0) - 'A'.charCodeAt(0) + 1);
      cellUpdates.push({
        row: row,
        col: colNum,
        value: fill[col]
      });
    }
  }

  // Apply cell updates in batch
  for (var j = 0; j < cellUpdates.length; j++) {
    try {
      sheet.getRange(cellUpdates[j].row, cellUpdates[j].col)
           .setValue(cellUpdates[j].value);
      filled++;
    } catch(e) {
      errors.push('Failed to fill R' + cellUpdates[j].row +
                  'C' + cellUpdates[j].col + ': ' + e.message);
    }
  }

  return {
    status: 'ok',
    sheetName: SHEET_NAME,
    newRowsAdded: added,
    cellsFilled: filled,
    columns: colMap,
    errors: errors,
    totalRows: sheet.getLastRow()
  };
}

/**
 * Update the vote columns of existing rows.
 *
 * Columns come from the header row, and every value is shape-checked before
 * it is written: a rating can only go to YN Rating / 5-Star Avg, a vote count
 * only to YN Votes / 5-Star Total, and nothing is ever written to Notes.
 *
 * Expected payload:
 * {
 *   "action": "votes",
 *   "votes": {
 *     "UID": { "yn_rating": "3.5/5", "yn_votes": "42",
 *              "stars_avg": "4.2/5", "stars_total": "565" }
 *   },
 *   "uid_to_row": { "UID": 5 }        // optional, rebuilt from column F if empty
 * }
 */
function updateVotes(payload) {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var votes = payload.votes || {};
  var uidToRow = payload.uid_to_row || {};
  var dryRun = payload.dry_run === true;

  var lastRow = sheet.getLastRow();
  if (lastRow < 2) {
    return { status: 'ok', updated: 0, skipped: 0, changed: 0, errors: [] };
  }

  // Read the used block once: building the UID index and comparing against the
  // current values means only cells whose value really changed are written.
  var width = Math.max(sheet.getLastColumn(), colMap.totalCols);
  var data = sheet.getRange(2, 1, lastRow - 1, width).getValues();

  if (Object.keys(uidToRow).length === 0) {
    for (var i = 0; i < data.length; i++) {
      var uidCell = data[i][colMap.uid - 1];
      if (uidCell) uidToRow[uidCell] = i + 2;
    }
  }

  var updated = 0;
  var skipped = 0;
  var rejected = 0;
  var changes = [];
  var errors = [];

  for (var uid in votes) {
    if (!votes.hasOwnProperty(uid)) continue;

    var row = uidToRow[uid];
    if (!row) {
      skipped++;
      continue;
    }

    var v = votes[uid];
    var rowErrors = [];
    var rowChanges = [];

    for (var f = 0; f < VOTE_FIELDS.length; f++) {
      var field = VOTE_FIELDS[f];
      var value = v[field];
      if (value === undefined || value === null || value === '') continue;

      var kind = classifyCell(value);
      if (kind !== EXPECTED_KIND[field]) {
        rowErrors.push(field + '=' + JSON.stringify(value) + ' looks like ' +
                       kind + ', expected ' + EXPECTED_KIND[field]);
        continue;
      }

      var col = colMap[field];
      var current = data[row - 2][col - 1];
      if (String(current) !== String(value)) {
        rowChanges.push({ row: row, col: col, value: value });
      }
    }

    if (rowErrors.length) {
      // Reject the whole row: never write half of a row's vote block.
      rejected++;
      errors.push('R' + row + ': ' + rowErrors.join('; '));
      continue;
    }
    for (var rc = 0; rc < rowChanges.length; rc++) {
      changes.push(rowChanges[rc]);
    }
    updated++;
  }

  if (!dryRun) {
    for (var c = 0; c < changes.length; c++) {
      sheet.getRange(changes[c].row, changes[c].col).setValue(changes[c].value);
    }
  }

  return {
    status: 'ok',
    updated: updated,
    skipped: skipped,
    rejected: rejected,
    changed: changes.length,
    dryRun: dryRun,
    columns: colMap,
    errors: errors
  };
}

/**
 * Make sure the optional MX URL / MX Status headers exist (after Notes).
 * Returns the labels that were written.
 */
function ensureMxHeaders(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  var headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var present = {};
  var lastUsed = 0;
  for (var c = 0; c < headers.length; c++) {
    var label = String(headers[c]).trim();
    var field = HEADER_ALIASES[normaliseHeader(label)];
    if (field) present[field] = true;
    if (label) lastUsed = Math.max(lastUsed, c + 1);
  }
  var written = [];
  var next = Math.max(lastUsed + 1, 13);
  if (!present.mx_url) {
    while (next <= headers.length && String(headers[next - 1]).trim()) next++;
    sheet.getRange(1, next).setValue('MX URL');
    written.push('MX URL');
    next++;
  }
  if (!present.mx_status) {
    while (next <= headers.length && String(headers[next - 1]).trim()) next++;
    sheet.getRange(1, next).setValue('MX Status');
    written.push('MX Status');
  }
  return written;
}

/**
 * Fill the optional MX URL / MX Status columns.
 *
 * Payload: {"action": "mx_links",
 *           "links": {"<uid>": {"url": "https://tm.mania.exchange/mapshow/1",
 *                              "status": "public"}}}
 *
 * The MX URL cell is written as a clickable HYPERLINK formula labelled
 * "MX <map id>"; MX Status is plain text (public / unlisted / unreleased /
 * private / name match / not found). Rows are matched by UID from the sheet,
 * never by position. Headers are added first if the columns are missing.
 */
function updateMxLinks(payload) {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  ensureMxHeaders(sheet);
  var colMap = getColumnMap(sheet);

  var links = payload.links || {};
  var lastRow = sheet.getLastRow();
  if (lastRow < 2) {
    return { status: 'ok', updated: 0, errors: [] };
  }

  var count = lastRow - 1;
  var uidColumn = sheet.getRange(2, colMap.uid, count, 1).getValues();
  var urlRange = sheet.getRange(2, colMap.mx_url, count, 1);
  var statusRange = sheet.getRange(2, colMap.mx_status, count, 1);
  var urlFormulas = urlRange.getFormulas();
  var urlTexts = urlRange.getDisplayValues();
  var statuses = statusRange.getValues();

  var outUrls = [];
  var outStatuses = [];
  var updated = 0;
  for (var i = 0; i < count; i++) {
    var uid = String(uidColumn[i][0]).trim();
    var info = links[uid];
    var url = urlFormulas[i][0] || urlTexts[i][0] || '';
    var status = statuses[i][0] || '';
    if (info && uid) {
      if (info.url) {
        var label = info.label || ('MX ' + String(info.url).split('/').pop());
        url = '=HYPERLINK("' + info.url + '","' + label + '")';
      } else {
        url = '';
      }
      status = info.status || '';
      updated++;
    }
    outUrls.push([url]);
    outStatuses.push([status]);
  }

  urlRange.setFormulas(outUrls);
  statusRange.setValues(outStatuses);

  return {
    status: 'ok',
    updated: updated,
    rows: count,
    columns: { mx_url: colMap.mx_url, mx_status: colMap.mx_status }
  };
}

/**
 * Plan the repair of one row's vote block.
 *
 * Returns null when the row is already correct, otherwise
 * { action, changes, notesPreserved } where action is
 * 'shift_left' | 'clear_notes' | 'unrecognised'.
 */
function planRepairRow(values) {
  var current = {};
  var kinds = {};
  for (var i = 0; i < REPAIR_FIELDS.length; i++) {
    var field = REPAIR_FIELDS[i];
    current[field] = values[field];
    kinds[field] = classifyCell(values[field]);
  }

  if (rowProblems(current).length === 0) return null;

  // Legacy layout: the vote block sits one column to the right, i.e. the
  // block [I, J, K, L] holds [rating, count, rating, count]. Column H can be
  // empty, hold a stray count (junk "0" next to the shifted block) or a real
  // text note from the very first layout (Notes in H).
  var avgOk = (kinds.stars_avg === 'empty' || kinds.stars_avg === 'count');
  var totalOk = (kinds.stars_total === 'empty' || kinds.stars_total === 'rating');
  var headOk = (kinds.yn_rating === 'empty' || kinds.yn_rating === 'count' || kinds.yn_rating === 'text');
  var tailOk = (kinds.notes === 'empty' || kinds.notes === 'count' || kinds.notes === 'text');
  if (kinds.yn_votes === 'rating' && avgOk && totalOk && headOk && tailOk) {
    var noteFromH = kinds.yn_rating === 'text' ? current.yn_rating : '';
    var noteFromL = kinds.notes === 'text' ? current.notes : '';
    var mergedNote;
    if (noteFromH && noteFromL) {
      mergedNote = noteFromH + ' | ' + noteFromL;
    } else {
      mergedNote = noteFromH || noteFromL;
    }
    var noteIsText = !!mergedNote;
    var shifted = {
      yn_rating: current.yn_votes,
      yn_votes: current.stars_avg,
      stars_avg: current.stars_total,
      // A real note is never consumed as a vote count.
      stars_total: kinds.notes === 'count' ? current.notes : '',
      notes: mergedNote
    };
    if (rowProblems(shifted).length === 0) {
      var changes = {};
      for (var f = 0; f < REPAIR_FIELDS.length; f++) {
        var key = REPAIR_FIELDS[f];
        if (String(shifted[key]) !== String(current[key])) {
          changes[key] = shifted[key];
        }
      }
      return {
        action: 'shift_left',
        changes: changes,
        notesPreserved: noteIsText,
        notesCleared: kinds.notes === 'count'
      };
    }
  }

  // Partially repaired row: H already holds a rating (someone copied the
  // first cell) while I..L still hold the old shifted block
  // [duplicate rating, count, rating, count]. Finish the move: I <- J
  // (YN Votes), J <- K (5-Star Avg), K <- L (5-Star Total when it is a
  // count) and keep/clear Notes. Without this branch the row is misread as
  // "only Notes is wrong" and the 5-Star Total count in L is lost.
  if (kinds.yn_rating === 'rating' && kinds.yn_votes === 'rating' &&
      kinds.stars_avg === 'count' && kinds.stars_total === 'rating' &&
      tailOk) {
    var tailNoteIsText = kinds.notes === 'text';
    var tailShifted = {
      yn_rating: current.yn_rating,
      yn_votes: current.stars_avg,
      stars_avg: current.stars_total,
      stars_total: kinds.notes === 'count' ? current.notes : '',
      notes: tailNoteIsText ? current.notes : ''
    };
    if (rowProblems(tailShifted).length === 0) {
      var tailChanges = {};
      for (var tf = 0; tf < REPAIR_FIELDS.length; tf++) {
        var tailKey = REPAIR_FIELDS[tf];
        if (String(tailShifted[tailKey]) !== String(current[tailKey])) {
          tailChanges[tailKey] = tailShifted[tailKey];
        }
      }
      return {
        action: 'shift_left',
        changes: tailChanges,
        notesPreserved: tailNoteIsText,
        notesCleared: kinds.notes === 'count'
      };
    }
  }

  // A vote count can never be a legitimate note; it is a mis-shifted value.
  if (kinds.notes === 'count') {
    return {
      action: 'clear_notes',
      changes: { notes: '' },
      notesPreserved: false,
      notesCleared: true
    };
  }

  // Anything else is left untouched; the next votes refresh rewrites it.
  return { action: 'unrecognised', changes: {}, notesPreserved: false, notesCleared: false };
}

/**
 * One-time safe repair for rows written by the old hard-coded column indices:
 * YN Rating in I, YN Votes in J, 5-Star Avg in K, 5-Star Total in L (Notes).
 *
 * Values are moved one column left into H..K, real text notes in L are kept,
 * stray vote counts in L are cleared, and every repaired row is re-validated
 * before it is written. Rows that cannot be recognised are reported and left
 * untouched.
 *
 * Call from the sheet menu ("Fix shifted YN/5-Star columns") or POST
 * {"action": "fix_columns", "dry_run": true} for a preview.
 */
function fixShiftedColumns(payload) {
  payload = payload || {};
  var dryRun = payload.dry_run === true;

  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var report = {
    status: 'ok',
    dryRun: dryRun,
    shifted: 0,
    notesPreserved: 0,
    notesCleared: 0,
    unrecognised: 0,
    changes: 0,
    columns: colMap,
    missingHeaders: colMap.missing,
    examples: [],
    unrecognisedRows: []
  };

  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return report;

  var width = Math.max(sheet.getLastColumn(), colMap.totalCols);
  var data = sheet.getRange(2, 1, lastRow - 1, width).getValues();
  var pending = [];

  for (var i = 0; i < data.length; i++) {
    var rowNo = i + 2;
    var values = {};
    for (var f = 0; f < REPAIR_FIELDS.length; f++) {
      var field = REPAIR_FIELDS[f];
      var col = colMap[field];
      var raw = data[i][col - 1];
      values[field] = (raw === null || raw === undefined) ? '' : raw;
    }

    var plan = planRepairRow(values);
    if (!plan) continue;

    if (plan.action === 'shift_left') {
      report.shifted++;
      if (plan.notesPreserved) report.notesPreserved++;
      if (plan.notesCleared) report.notesCleared++;
    } else if (plan.action === 'clear_notes') {
      report.notesCleared++;
    } else {
      report.unrecognised++;
      if (report.unrecognisedRows.length < 20) report.unrecognisedRows.push(rowNo);
      continue;
    }

    for (var key in plan.changes) {
      if (!plan.changes.hasOwnProperty(key)) continue;
      pending.push({ row: rowNo, col: colMap[key], value: plan.changes[key] });
      report.changes++;
      if (report.examples.length < 10) {
        report.examples.push({
          row: rowNo,
          field: key,
          from: values[key],
          to: plan.changes[key]
        });
      }
    }
  }

  if (!dryRun) {
    for (var p = 0; p < pending.length; p++) {
      sheet.getRange(pending[p].row, pending[p].col).setValue(pending[p].value);
    }
  }

  return report;
}

/**
 * Validation only: list every row whose vote block does not match its headers.
 */
function checkVoteColumns() {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var result = {
    status: 'ok',
    columns: colMap,
    missingHeaders: colMap.missing,
    problems: [],
    problemCount: 0,
    legacyRows: 0
  };

  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return result;

  var width = Math.max(sheet.getLastColumn(), colMap.totalCols);
  var data = sheet.getRange(2, 1, lastRow - 1, width).getValues();

  for (var i = 0; i < data.length; i++) {
    var uid = data[i][colMap.uid - 1];
    if (!uid) continue;

    var values = {};
    for (var f = 0; f < REPAIR_FIELDS.length; f++) {
      var field = REPAIR_FIELDS[f];
      var raw = data[i][colMap[field] - 1];
      values[field] = (raw === null || raw === undefined) ? '' : raw;
    }

    var plan = planRepairRow(values);
    if (plan && plan.action === 'shift_left') {
      result.legacyRows++;
      if (result.problems.length < 50) {
        result.problems.push('R' + (i + 2) + ': vote block shifted one column right');
      }
    } else if (plan) {
      var found = rowProblems(values);
      for (var k = 0; k < found.length && result.problems.length < 50; k++) {
        result.problems.push('R' + (i + 2) + ': ' + found[k]);
      }
    }
  }

  result.problemCount = result.problems.length;
  return result;
}

/**
 * Menu wrapper: show the validation report in a dialog.
 */
function showVoteColumnReport() {
  var result = checkVoteColumns();
  var msg = result.problemCount === 0 && result.legacyRows === 0
    ? 'Vote columns look correct (H..K ratings/counts, Notes in L).'
    : 'Rows needing repair: ' + result.legacyRows +
      '\nOther problems: ' + result.problemCount +
      '\n\n' + result.problems.slice(0, 20).join('\n');
  SpreadsheetApp.getUi().alert(msg);
}

/**
 * 0-based column index -> spreadsheet letter (7 -> 'H').
 */
function colLetter(index) {
  var letters = '';
  while (index > 0) {
    var rem = (index - 1) % 26;
    letters = String.fromCharCode(65 + rem) + letters;
    index = Math.floor((index - 1) / 26);
  }
  return letters;
}

/**
 * Validation only, Notes column on its own.
 *
 * Notes must be free text. A vote count (505) or a rating ("3.4/5") sitting in
 * that column is a leftover from the shifted write; it is reported here
 * separately from the vote columns so Notes can be checked on its own.
 */
function checkNotesColumn() {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var result = {
    status: 'ok',
    column: colLetter(colMap.notes),
    problems: [],
    problemCount: 0,
    numericNotes: 0,
    ratingNotes: 0,
    textNotes: 0
  };

  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return result;

  var width = Math.max(sheet.getLastColumn(), colMap.totalCols);
  var data = sheet.getRange(2, 1, lastRow - 1, width).getValues();

  for (var i = 0; i < data.length; i++) {
    if (!data[i][colMap.uid - 1]) continue;
    var raw = data[i][colMap.notes - 1];
    var kind = classifyCell(raw);

    if (kind === 'empty') continue;
    if (kind === 'text') {
      result.textNotes++;
      continue;
    }
    if (kind === 'count') result.numericNotes++;
    else result.ratingNotes++;
    if (result.problems.length < 50) {
      result.problems.push('R' + (i + 2) + ': Notes=' + JSON.stringify(raw) +
                           ' looks like ' + kind + ', expected text');
    }
  }

  result.problemCount = result.problems.length;
  return result;
}

/**
 * Menu wrapper: show the Notes-only validation report.
 */
function showNotesColumnReport() {
  var result = checkNotesColumn();
  var msg = result.problemCount === 0
    ? 'Notes column (' + result.column + ') is clean: ' +
      result.textNotes + ' text note(s).'
    : 'Notes problems: ' + result.problemCount +
      ' (vote counts: ' + result.numericNotes +
      ', ratings: ' + result.ratingNotes + ')\n\n' +
      result.problems.slice(0, 20).join('\n');
  SpreadsheetApp.getUi().alert(msg);
}

/**
 * Repair the Notes column only, leaving the vote columns untouched.
 *
 * A vote count in Notes is always a leftover from the shifted write, so it is
 * cleared. A rating-looking value is reported but NOT deleted: it is
 * ambiguous, so it needs a human decision.
 */
function fixNotesColumn(payload) {
  payload = payload || {};
  var dryRun = payload.dry_run === true;

  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var colMap = getColumnMap(sheet);

  var report = {
    status: 'ok',
    dryRun: dryRun,
    column: colLetter(colMap.notes),
    cleared: 0,
    leftForReview: 0,
    textNotes: 0,
    examples: [],
    reviewRows: []
  };

  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return report;

  var width = Math.max(sheet.getLastColumn(), colMap.totalCols);
  var data = sheet.getRange(2, 1, lastRow - 1, width).getValues();

  for (var i = 0; i < data.length; i++) {
    var rowNo = i + 2;
    if (!data[i][colMap.uid - 1]) continue;

    var raw = data[i][colMap.notes - 1];
    var kind = classifyCell(raw);

    if (kind === 'empty') continue;
    if (kind === 'text') {
      report.textNotes++;
      continue;
    }
    if (kind === 'count') {
      report.cleared++;
      if (report.examples.length < 10) {
        report.examples.push({ row: rowNo, value: raw });
      }
      if (!dryRun) sheet.getRange(rowNo, colMap.notes).setValue('');
    } else {
      report.leftForReview++;
      if (report.reviewRows.length < 20) report.reviewRows.push(rowNo);
    }
  }

  return report;
}

/**
 * Renumber column A sequentially (1, 2, 3...) without reordering rows
 * POST with: {"action": "renumber"}
 */
function renumberColumnA() {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return { status: 'ok', message: 'Nothing to renumber' };

  var nums = [];
  for (var i = 2; i <= lastRow; i++) {
    nums.push([i - 1]);
  }
  sheet.getRange(2, 1, nums.length, 1).setValues(nums);

  return { status: 'ok', message: 'Column A renumbered', rows: nums.length };
}

/**
 * Sort sheet by Uploaded At (column E) descending — DEPRECATED, use renumberColumnA instead
 * POST with: {"action": "sort"}
 */
function sortSheetByUploaded() {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return { status: 'ok', message: 'Nothing to sort' };

  var width = Math.max(sheet.getLastColumn(), 12);
  // Collect rows 2..lastRow with parsed date from column E
  var rows = sheet.getRange(2, 1, lastRow - 1, width).getValues();
  var parsed = rows.map(function(row, i) {
    var raw = row[4]; // column E (0-indexed: 4)
    var d = null;
    if (raw instanceof Date) {
      d = raw.getTime();
    } else if (raw && raw !== '') {
      // Try parsing "YYYY-MM-DD HH:MM:SS" or similar
      var s = raw.toString().trim().replace('T', ' ').replace('Z', '');
      var p = new Date(s);
      d = isNaN(p.getTime()) ? 0 : p.getTime();
    }
    return { row: row, d: d || 0, idx: i };
  });

  // Sort descending by date (newest first); rows without date go to bottom
  parsed.sort(function(a, b) {
    if (a.d && !b.d) return -1;
    if (!a.d && b.d) return 1;
    return b.d - a.d;
  });

  // Write back in sorted order
  var sortedValues = parsed.map(function(p) { return p.row; });
  sheet.getRange(2, 1, sortedValues.length, width).setValues(sortedValues);

  // Re-number column A (row numbers) after sort
  for (var s = 0; s < sortedValues.length; s++) {
    sheet.getRange(s + 2, 1).setValue(s + 1);
  }

  return { status: 'ok', message: 'Sorted by Uploaded At (descending), renumbered', rows: sortedValues.length };
}

/**
 * Add the vote headers if they don't exist (H=YN Rating .. L=Notes).
 * POST with: {"action": "setup"}
 */
function addHeaders() {
  var ss = SpreadsheetApp.openById(SHEET_ID);
  var sheet = getSheet(ss);
  var lastCol = Math.max(sheet.getLastColumn(), CANONICAL_COLUMNS.length);
  var headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0];

  var present = {};
  for (var c = 0; c < headers.length; c++) {
    var field = HEADER_ALIASES[normaliseHeader(headers[c])];
    if (field) present[field] = true;
  }

  var written = [];
  for (var i = 0; i < CANONICAL_COLUMNS.length; i++) {
    var key = CANONICAL_COLUMNS[i][0];
    var label = CANONICAL_COLUMNS[i][1];
    if (present[key]) continue;
    sheet.getRange(1, i + 1).setValue(label);
    written.push(label);
  }

  return {
    status: 'ok',
    message: 'Headers added/verified',
    written: written
  };
}
