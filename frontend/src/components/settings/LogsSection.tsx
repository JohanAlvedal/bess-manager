import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ChevronDown, ChevronRight, Copy, Pause, Play } from 'lucide-react';
import { fetchLogTail } from '../../api/scheduleApi';

const TAIL_LINES = 500;
const REFRESH_MS = 5000;

type Level = 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR' | 'CRITICAL';
type LevelFilter = 'all' | 'warning' | 'error';

const LEVEL_RANK: Record<Level, number> = { DEBUG: 0, INFO: 1, WARNING: 2, ERROR: 3, CRITICAL: 4 };
const FILTER_MIN_RANK: Record<LevelFilter, number> = { all: 0, warning: 2, error: 3 };

const LEVEL_CLASS: Record<Level, string> = {
  DEBUG: 'text-gray-400 dark:text-gray-500',
  INFO: 'text-gray-800 dark:text-gray-200',
  WARNING: 'text-yellow-700 dark:text-yellow-400',
  ERROR: 'text-red-600 dark:text-red-400',
  CRITICAL: 'text-red-700 dark:text-red-300 font-semibold',
};

// Matches the file format in backend/log_config.py: "<time> | <LEVEL> | <module> - <msg>"
const LEVEL_PATTERN = /^\S+ \S+ \| (DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*\|/;

interface LogLine {
  text: string;
  level: Level;
}

// Continuation lines (tracebacks, multi-line messages) carry no level of their
// own, so they inherit the level of the entry they belong to.
const parseLines = (raw: string): LogLine[] => {
  let current: Level = 'INFO';
  return raw.split('\n').filter(Boolean).map(text => {
    const match = LEVEL_PATTERN.exec(text);
    if (match) current = match[1] as Level;
    return { text, level: current };
  });
};

const errorMessage = (err: unknown): string => (err instanceof Error ? err.message : String(err));

export const LogsSection: React.FC = () => {
  const [open, setOpen] = useState(false);
  const [paused, setPaused] = useState(false);
  const [raw, setRaw] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<LevelFilter>('all');
  const [search, setSearch] = useState('');
  const scrollRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    try {
      setRaw(await fetchLogTail(TAIL_LINES));
      setError(null);
    } catch (err) {
      setError(errorMessage(err));
    }
  }, []);

  useEffect(() => {
    if (!open) return;
    load();
    if (paused) return;
    const interval = setInterval(load, REFRESH_MS);
    return () => clearInterval(interval);
  }, [open, paused, load]);

  const visible = useMemo(() => {
    if (raw === null) return [];
    const needle = search.trim().toLowerCase();
    return parseLines(raw).filter(
      line =>
        LEVEL_RANK[line.level] >= FILTER_MIN_RANK[filter] &&
        (needle === '' || line.text.toLowerCase().includes(needle))
    );
  }, [raw, filter, search]);

  useEffect(() => {
    if (!paused && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [visible, paused]);

  const copyVisible = () => {
    navigator.clipboard.writeText(visible.map(l => l.text).join('\n'));
  };

  return (
    <div className="bg-white dark:bg-gray-800 rounded-xl shadow-sm border border-gray-200 dark:border-gray-700 p-4 space-y-3">
      <button
        type="button"
        onClick={() => setOpen(o => !o)}
        className="flex items-center gap-1.5 text-sm font-semibold text-gray-900 dark:text-white"
        aria-expanded={open}
      >
        {open ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
        Logs
      </button>

      {open && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <div className="inline-flex rounded-md bg-gray-100 dark:bg-gray-700 p-0.5 text-xs" role="tablist" aria-label="Log level">
              {(['all', 'warning', 'error'] as LevelFilter[]).map(f => (
                <button
                  key={f}
                  type="button"
                  role="tab"
                  aria-selected={filter === f}
                  onClick={() => setFilter(f)}
                  className={`px-2.5 py-1 rounded ${
                    filter === f
                      ? 'bg-white dark:bg-gray-900 text-gray-900 dark:text-white shadow-sm'
                      : 'text-gray-600 dark:text-gray-300'
                  }`}
                >
                  {f === 'all' ? 'All' : f === 'warning' ? 'Warnings+' : 'Errors'}
                </button>
              ))}
            </div>
            <input
              type="search"
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder="Search"
              className="flex-1 min-w-[8rem] px-2 py-1 text-xs rounded-md border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-900 text-gray-900 dark:text-white"
            />
            <button
              type="button"
              onClick={() => setPaused(p => !p)}
              className="px-2.5 py-1 text-xs text-gray-700 dark:text-gray-300 bg-gray-100 dark:bg-gray-700 rounded-md hover:bg-gray-200 dark:hover:bg-gray-600 flex items-center gap-1"
            >
              {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
              {paused ? 'Resume' : 'Pause'}
            </button>
            <button
              type="button"
              onClick={copyVisible}
              className="px-2.5 py-1 text-xs text-gray-700 dark:text-gray-300 bg-gray-100 dark:bg-gray-700 rounded-md hover:bg-gray-200 dark:hover:bg-gray-600 flex items-center gap-1"
            >
              <Copy className="h-3.5 w-3.5" />
              Copy
            </button>
          </div>

          {error ? (
            <p className="text-sm text-red-600 dark:text-red-400">Could not load log: {error}</p>
          ) : raw === null ? (
            <p className="text-sm text-gray-500 dark:text-gray-400">Loading log...</p>
          ) : (
            <div
              ref={scrollRef}
              className="h-96 overflow-auto rounded-md bg-gray-50 dark:bg-gray-900 p-2 font-mono text-[11px] leading-snug"
            >
              {visible.length === 0 ? (
                <p className="text-gray-500 dark:text-gray-400">No matching lines.</p>
              ) : (
                visible.map((line, i) => (
                  <div key={i} className={`whitespace-pre-wrap break-all ${LEVEL_CLASS[line.level]}`}>
                    {line.text}
                  </div>
                ))
              )}
            </div>
          )}
          <p className="text-xs text-gray-500 dark:text-gray-400">
            Last {TAIL_LINES} lines of today's log, refreshed every {REFRESH_MS / 1000} s.
          </p>
        </>
      )}
    </div>
  );
};
