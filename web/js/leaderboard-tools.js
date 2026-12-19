/* Issue #685: Client-side leaderboard search/filter, stable column sorting, and GFM Markdown copy. */
(function (root) {
  'use strict';

  const NUMERIC_KEYS = new Set(['points', 'played', 'wins', 'draws', 'losses', 'elo']);
  const SUPPORTED_SORT_KEYS = new Set(['default', 'name', 'points', 'played', 'wins', 'draws', 'losses', 'elo']);

  function normalizeText(value) {
    if (value === null || value === undefined) return '';
    return String(value);
  }

  function parseNumeric(value) {
    if (typeof value === 'number') {
      return Number.isFinite(value) ? value : null;
    }
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    if (!trimmed || trimmed === '—' || trimmed === '–' || trimmed === '-' || trimmed.toLowerCase() === 'n/a') {
      return null;
    }
    const normalized = trimmed.replace(/\s+/g, '').replace(',', '.');
    const parsed = Number(normalized);
    return Number.isFinite(parsed) ? parsed : null;
  }

  function rowSearchHaystack(row) {
    if (row === null || row === undefined) return '';
    if (typeof row === 'string' || typeof row === 'number') {
      return String(row).toLowerCase();
    }
    if (Array.isArray(row)) {
      return row.map(normalizeText).join(' ').toLowerCase();
    }
    if (typeof row === 'object') {
      const parts = [];
      for (const field of ['name', 'quantization', 'quant', 'model', 'filename', 'label', 'searchText']) {
        const val = row[field];
        if (typeof val === 'string' && val.trim()) {
          parts.push(val);
        }
      }
      return parts.join(' ').toLowerCase();
    }
    return '';
  }

  /**
   * Case-insensitive filtering by model name / quantization.
   * Empty or whitespace-only query returns all rows unchanged (shallow copy).
   */
  function filterRows(rows, query) {
    if (!Array.isArray(rows)) return [];
    const cleaned = typeof query === 'string' ? query.trim().toLowerCase() : '';
    if (!cleaned) return rows.slice();
    const tokens = cleaned.split(/\s+/).filter(Boolean);
    if (!tokens.length) return rows.slice();
    return rows.filter(function (row) {
      const haystack = rowSearchHaystack(row);
      for (let i = 0; i < tokens.length; i += 1) {
        if (haystack.indexOf(tokens[i]) === -1) return false;
      }
      return true;
    });
  }

  function extractSortValue(row, key) {
    if (row === null || row === undefined || typeof row !== 'object') return null;
    if (key === 'name') {
      return normalizeText(row.name !== undefined ? row.name : (row.model !== undefined ? row.model : row.label)).trim();
    }
    if (key === 'played') {
      return row.played !== undefined ? row.played : row.games;
    }
    return row[key];
  }

  function parseSortSpec(key, direction) {
    let sortKey = typeof key === 'string' ? key.trim().toLowerCase() : 'default';
    let sortDir = typeof direction === 'string' ? direction.trim().toLowerCase() : '';
    if (sortKey.indexOf(':') !== -1) {
      const parts = sortKey.split(':');
      sortKey = parts[0].trim();
      if (!sortDir && parts[1]) {
        sortDir = parts[1].trim();
      }
    }
    if (!sortKey || !SUPPORTED_SORT_KEYS.has(sortKey)) {
      return { key: 'default', direction: 'asc' };
    }
    if (sortKey === 'default') {
      return { key: 'default', direction: 'asc' };
    }
    if (sortDir !== 'asc' && sortDir !== 'desc') {
      sortDir = sortKey === 'name' ? 'asc' : 'desc';
    }
    return { key: sortKey, direction: sortDir };
  }

  /**
   * Stable sort for leaderboard rows.
   * `default` preserves original order. Supported keys:
   * `name`, `points`, `played`, `wins`, `draws`, `losses`, `elo` in `asc`/`desc`.
   */
  function sortRows(rows, key, direction) {
    if (!Array.isArray(rows)) return [];
    const spec = parseSortSpec(key, direction);
    if (spec.key === 'default') return rows.slice();

    const dirMultiplier = spec.direction === 'asc' ? 1 : -1;
    const isNumeric = NUMERIC_KEYS.has(spec.key);
    const decorated = rows.map(function (row, index) {
      return { row: row, index: index, value: extractSortValue(row, spec.key) };
    });

    decorated.sort(function (a, b) {
      let cmp = 0;
      if (isNumeric) {
        const aNum = parseNumeric(a.value);
        const bNum = parseNumeric(b.value);
        if (aNum === null && bNum === null) {
          cmp = 0;
        } else if (aNum === null) {
          return 1;
        } else if (bNum === null) {
          return -1;
        } else {
          cmp = (aNum - bNum) * dirMultiplier;
        }
      } else {
        const aStr = normalizeText(a.value);
        const bStr = normalizeText(b.value);
        cmp = aStr.localeCompare(bStr, 'pl', { sensitivity: 'base', numeric: true });
        if (cmp === 0) {
          cmp = aStr.toLowerCase().localeCompare(bStr.toLowerCase());
        }
        cmp *= dirMultiplier;
      }
      return cmp !== 0 ? cmp : a.index - b.index;
    });

    return decorated.map(function (item) { return item.row; });
  }

  /**
   * Safely escapes a single cell value for a GFM Markdown table.
   * Neutralizes CR/LF line breaks and escapes pipe characters (and preceding backslashes).
   */
  function escapeMarkdownCell(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/\r\n|\r|\n/g, ' ')
      .replace(/(\\*)\|/g, '$1$1\\|')
      .trim();
  }

  /**
   * Formats headers and rows into a valid, safely escaped GFM Markdown table.
   */
  function formatMarkdownTable(headers, rows) {
    if (!Array.isArray(headers) || headers.length === 0) return '';
    const colCount = headers.length;
    const escapedHeaders = headers.map(escapeMarkdownCell);
    const lines = [
      '| ' + escapedHeaders.join(' | ') + ' |',
      '| ' + escapedHeaders.map(function () { return '---'; }).join(' | ') + ' |',
    ];
    const safeRows = Array.isArray(rows) ? rows : [];
    for (let i = 0; i < safeRows.length; i += 1) {
      const rawRow = safeRows[i];
      const cells = [];
      for (let c = 0; c < colCount; c += 1) {
        let cellVal = '';
        if (Array.isArray(rawRow)) {
          cellVal = c < rawRow.length ? rawRow[c] : '';
        } else if (rawRow && typeof rawRow === 'object') {
          const headerKey = headers[c];
          if (headerKey in rawRow) {
            cellVal = rawRow[headerKey];
          } else {
            cellVal = '';
          }
        } else if (c === 0) {
          cellVal = rawRow;
        }
        cells.push(escapeMarkdownCell(cellVal));
      }
      lines.push('| ' + cells.join(' | ') + ' |');
    }
    return lines.join('\n');
  }

  function extractCellText(cell) {
    if (!cell) return '';
    const nodes = cell.childNodes;
    if (nodes && nodes.length) {
      let hasDetails = false;
      for (let i = 0; i < nodes.length; i += 1) {
        const node = nodes[i];
        if (node && node.nodeType === 1 && String(node.tagName || '').toLowerCase() === 'details') {
          hasDetails = true;
          break;
        }
      }
      if (hasDetails) {
        const textParts = [];
        for (let i = 0; i < nodes.length; i += 1) {
          const node = nodes[i];
          if (node && node.nodeType === 3) {
            textParts.push(node.textContent || '');
          }
        }
        return textParts.join('').trim();
      }
    }
    return normalizeText(cell.textContent).trim();
  }

  function detectColumnKey(th, index) {
    const cls = normalizeText(th && th.className).toLowerCase();
    const aria = normalizeText(th && th.getAttribute ? th.getAttribute('aria-label') : '').trim().toLowerCase();
    const label = normalizeText(th && th.textContent).trim().toLowerCase();
    const combined = [cls, aria, label].join(' ');

    if (cls.indexOf('standing-rank') !== -1 || label === '#' || aria === 'miejsce') return 'rank';
    if (cls.indexOf('standing-name') !== -1 || label === 'zawodnik' || label === 'model' || aria === 'zawodnik') return 'name';
    if (label === 'elo' || aria === 'elo') return 'elo';
    if (cls.indexOf('standing-points') !== -1 || label === 'pkt' || aria === 'punkty') return 'points';
    if (cls.indexOf('standing-played') !== -1 || label === 'partie' || label === 'g' || aria === 'partie' || aria === 'rozegrane') return 'played';
    if (aria === 'wygrane' || label === 'w') return 'wins';
    if (aria === 'remisy' || label === 'r' || label === 'd') return 'draws';
    if (aria === 'przegrane' || aria === 'porażki' || label === 'p' || label === 'l') return 'losses';
    if (combined.indexOf('elo') !== -1) return 'elo';
    return 'col_' + index;
  }

  function getTableParts(table) {
    if (!table) return null;
    const thead = table.tHead || (table.querySelector ? table.querySelector('thead') : null);
    let headerCells = [];
    if (thead && thead.rows && thead.rows.length) {
      headerCells = Array.from(thead.rows[0].cells || []);
    } else if (table.rows && table.rows.length) {
      headerCells = Array.from(table.rows[0].cells || []);
    }
    const tbody = (table.tBodies && table.tBodies[0]) || (table.querySelector ? table.querySelector('tbody') : null);
    let bodyRows = [];
    if (tbody && tbody.rows) {
      bodyRows = Array.from(tbody.rows);
    } else if (table.rows && table.rows.length > 1) {
      bodyRows = Array.from(table.rows).slice(1);
    }
    return {
      headerCells: headerCells,
      headers: headerCells.map(function (th) { return normalizeText(th.textContent).trim(); }),
      columnKeys: headerCells.map(detectColumnKey),
      tbody: tbody,
      bodyRows: bodyRows,
    };
  }

  function extractRowRecord(tr, columnKeys) {
    const cells = Array.from(tr.cells || []);
    const values = cells.map(extractCellText);
    const record = { tr: tr, cells: values };
    for (let i = 0; i < columnKeys.length; i += 1) {
      const key = columnKeys[i];
      if (key && !(key in record)) {
        record[key] = i < values.length ? values[i] : '';
      }
    }
    if (!record.name && values.length) {
      record.name = values[0];
    }
    return record;
  }

  function formatRowCountPl(count) {
    const n = Number(count) || 0;
    if (n === 1) return '1 wiersz';
    const mod10 = n % 10;
    const mod100 = n % 100;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
      return n + ' wiersze';
    }
    return n + ' wierszy';
  }

  function copyTextToClipboard(text) {
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      return Promise.resolve().then(function () {
        return navigator.clipboard.writeText(text);
      }).then(function () {
        return true;
      }).catch(function () {
        return fallbackCopyText(text);
      });
    }
    return Promise.resolve(fallbackCopyText(text));
  }

  function fallbackCopyText(text) {
    if (typeof document === 'undefined' || !document.body || typeof document.createElement !== 'function') {
      return false;
    }
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.opacity = '0';
      area.style.pointerEvents = 'none';
      document.body.appendChild(area);
      if (typeof area.select === 'function') area.select();
      const ok = typeof document.execCommand === 'function' ? Boolean(document.execCommand('copy')) : false;
      if (area.parentNode) area.parentNode.removeChild(area);
      return ok;
    } catch (_err) {
      return false;
    }
  }

  /**
   * Attaches filter/sort/Markdown-copy behavior to a standings/leaderboard host
   * and toolbar. Guarantees ZERO DOM mutations on the table when query is empty
   * and sort is `default`.
   */
  function attachLeaderboardTools(options) {
    const opts = options || {};
    const host = opts.host || (typeof document !== 'undefined' ? document.getElementById('tournament-standings') : null);
    const toolbar = opts.toolbar || (typeof document !== 'undefined' ? document.getElementById('leaderboard-tools') : null);
    if (!host || !toolbar) return null;

    const filterInput = opts.filterInput || toolbar.querySelector('#leaderboard-filter');
    const sortSelect = opts.sortSelect || toolbar.querySelector('#leaderboard-sort');
    const copyButton = opts.copyButton || toolbar.querySelector('#leaderboard-copy-md');
    const statusEl = opts.statusEl || toolbar.querySelector('#leaderboard-tools-status');

    const originalRowsMap = new WeakMap();
    const touchedTables = new WeakSet();
    let applying = false;

    function setStatus(message) {
      if (statusEl) statusEl.textContent = message;
    }

    function getTable() {
      return host.querySelector ? host.querySelector('table') : null;
    }

    function currentState() {
      const query = filterInput ? normalizeText(filterInput.value) : '';
      const sortRaw = sortSelect ? normalizeText(sortSelect.value) : 'default';
      const spec = parseSortSpec(sortRaw);
      return {
        query: query,
        trimmedQuery: query.trim(),
        sortKey: spec.key,
        sortDirection: spec.direction,
        isDefault: !query.trim() && spec.key === 'default',
      };
    }

    function applyToTable(fromUserAction) {
      if (applying) return;
      const state = currentState();
      const table = getTable();

      if (!table) {
        if (fromUserAction && state.isDefault) setStatus('');
        return;
      }

      // CRITICAL CONTRACT (#685 / panel-compact-standings.cjs):
      // In default state (empty query + default sort), never mutate an untouched table.
      if (state.isDefault && !touchedTables.has(table)) {
        if (fromUserAction) setStatus('');
        return;
      }

      const parts = getTableParts(table);
      if (!parts || !parts.tbody || !parts.bodyRows.length) {
        if (fromUserAction && state.isDefault) setStatus('');
        return;
      }

      if (!originalRowsMap.has(table)) {
        originalRowsMap.set(table, parts.bodyRows.slice());
      }
      const originalRows = originalRowsMap.get(table);

      applying = true;
      try {
        if (state.isDefault) {
          for (let i = 0; i < originalRows.length; i += 1) {
            if (originalRows[i].hidden) originalRows[i].hidden = false;
          }
          const currentRows = Array.from(parts.tbody.rows || []);
          let orderDiffers = currentRows.length !== originalRows.length;
          if (!orderDiffers) {
            for (let i = 0; i < originalRows.length; i += 1) {
              if (currentRows[i] !== originalRows[i]) {
                orderDiffers = true;
                break;
              }
            }
          }
          if (orderDiffers) {
            for (let i = 0; i < originalRows.length; i += 1) {
              parts.tbody.appendChild(originalRows[i]);
            }
          }
          touchedTables.delete(table);
          if (fromUserAction) setStatus('');
          return;
        }

        touchedTables.add(table);
        const records = originalRows.map(function (tr) {
          return extractRowRecord(tr, parts.columnKeys);
        });
        const filtered = filterRows(records, state.query);
        const matchedRows = new Set(filtered.map(function (rec) { return rec.tr; }));
        const ordered = sortRows(records, state.sortKey, state.sortDirection);

        let needsReorder = false;
        const currentRows = Array.from(parts.tbody.rows || []);
        if (currentRows.length !== ordered.length) {
          needsReorder = true;
        } else {
          for (let i = 0; i < ordered.length; i += 1) {
            if (currentRows[i] !== ordered[i].tr) {
              needsReorder = true;
              break;
            }
          }
        }
        if (needsReorder) {
          for (let i = 0; i < ordered.length; i += 1) {
            parts.tbody.appendChild(ordered[i].tr);
          }
        }

        let visibleCount = 0;
        for (let i = 0; i < ordered.length; i += 1) {
          const tr = ordered[i].tr;
          const visible = matchedRows.has(tr);
          if (tr.hidden !== !visible) {
            tr.hidden = !visible;
          }
          if (visible) visibleCount += 1;
        }

        if (visibleCount === 0) {
          setStatus('Brak zawodników pasujących do filtra.');
        } else if (state.trimmedQuery) {
          setStatus('Widoczne: ' + visibleCount + ' / ' + ordered.length + '.');
        } else {
          setStatus('Posortowano: ' + formatRowCountPl(visibleCount) + '.');
        }
      } finally {
        applying = false;
      }
    }

    function exportVisibleMarkdown() {
      const table = getTable();
      if (!table) return '';
      const parts = getTableParts(table);
      if (!parts || !parts.headers.length) return '';
      const visibleRows = [];
      for (let i = 0; i < parts.bodyRows.length; i += 1) {
        const tr = parts.bodyRows[i];
        if (tr.hidden) continue;
        const cells = Array.from(tr.cells || []).map(extractCellText);
        visibleRows.push(cells);
      }
      if (!visibleRows.length) return '';
      return formatMarkdownTable(parts.headers, visibleRows);
    }

    function handleCopyClick() {
      const table = getTable();
      const parts = table ? getTableParts(table) : null;
      const visibleRows = [];
      if (parts && parts.headers.length) {
        for (let i = 0; i < parts.bodyRows.length; i += 1) {
          const tr = parts.bodyRows[i];
          if (tr.hidden) continue;
          visibleRows.push(Array.from(tr.cells || []).map(extractCellText));
        }
      }
      if (!visibleRows.length) {
        setStatus('Brak widocznych wierszy do skopiowania.');
        return Promise.resolve({ copied: false, markdown: '', rowCount: 0 });
      }
      const markdown = formatMarkdownTable(parts.headers, visibleRows);
      return copyTextToClipboard(markdown).then(function (copied) {
        if (copied) {
          setStatus('Skopiowano tabelę Markdown (' + formatRowCountPl(visibleRows.length) + ').');
        } else {
          setStatus('Nie udało się skopiować tabeli do schowka.');
        }
        return { copied: copied, markdown: markdown, rowCount: visibleRows.length };
      });
    }

    function onFilterInput() {
      applyToTable(true);
    }

    function onSortChange() {
      applyToTable(true);
    }

    if (filterInput) filterInput.addEventListener('input', onFilterInput);
    if (sortSelect) sortSelect.addEventListener('change', onSortChange);
    if (copyButton) copyButton.addEventListener('click', handleCopyClick);

    let observer = null;
    if (typeof MutationObserver === 'function') {
      observer = new MutationObserver(function () {
        if (applying) return;
        const state = currentState();
        if (state.isDefault) return;
        applyToTable(false);
      });
      observer.observe(host, { childList: true });
    }

    return {
      apply: function () { applyToTable(true); },
      exportVisibleMarkdown: exportVisibleMarkdown,
      copyMarkdown: handleCopyClick,
      reset: function () {
        if (filterInput) filterInput.value = '';
        if (sortSelect) sortSelect.value = 'default';
        applyToTable(true);
      },
      destroy: function () {
        if (observer) observer.disconnect();
        if (filterInput) filterInput.removeEventListener('input', onFilterInput);
        if (sortSelect) sortSelect.removeEventListener('change', onSortChange);
        if (copyButton) copyButton.removeEventListener('click', handleCopyClick);
      },
    };
  }

  let defaultController = null;
  function install() {
    if (defaultController) return defaultController;
    defaultController = attachLeaderboardTools();
    return defaultController;
  }

  const api = {
    filterRows: filterRows,
    sortRows: sortRows,
    escapeMarkdownCell: escapeMarkdownCell,
    formatMarkdownTable: formatMarkdownTable,
    extractCellText: extractCellText,
    attachLeaderboardTools: attachLeaderboardTools,
    install: install,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root && typeof root === 'object') {
    root.ArenaLeaderboardTools = api;
  }
  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', install, { once: true });
    } else {
      install();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
