"use client";

import { useState, useRef, useCallback, useEffect } from "react";
import { Search, X, Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { NODE_TYPE_META, type SearchResult } from "@/lib/graphTypes";
import { cn } from "@/lib/utils";

interface GraphSearchProps {
  repoId: string;
  onSelect: (nodeId: string) => void;
  branch?: string;
  commitSha?: string;
  disabled?: boolean;
}

export function GraphSearch({ repoId, onSelect, branch, commitSha, disabled = false }: GraphSearchProps) {
  const [query, setQuery] = useState("");
  const scopeKey = JSON.stringify([repoId, branch, commitSha]);
  const queryKey = JSON.stringify([scopeKey, query.trim()]);
  const [resultState, setResultState] = useState<{ key: string; results: SearchResult[]; hasSnapshot: boolean } | null>(null);
  const [status, setStatus] = useState({ key: queryKey, loading: false, error: null as string | null });
  const [open, setOpen] = useState(false);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const requestRef = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const results = resultState?.key === queryKey ? resultState.results : [];
  const hasSnapshot = resultState?.key === queryKey ? resultState.hasSnapshot : false;
  const loading = status.key === queryKey && status.loading;
  const error = status.key === queryKey ? status.error : null;

  useEffect(() => {
    requestRef.current += 1;
    setQuery("");
    setResultState(null);
    setOpen(false);
    setStatus({ key: queryKey, loading: false, error: null });
    if (debounceRef.current) clearTimeout(debounceRef.current);
    return () => {
      requestRef.current += 1;
      if (debounceRef.current) clearTimeout(debounceRef.current);
    };
  }, [repoId, branch, commitSha, disabled, scopeKey]);

  const search = useCallback(
    (q: string) => {
      const value = q.trim();
      const key = JSON.stringify([scopeKey, value]);
      if (disabled || value.length < 2) {
        requestRef.current += 1;
        setResultState(null);
        setStatus({ key, loading: false, error: null });
        setOpen(false);
        return;
      }
      const requestId = ++requestRef.current;
      setResultState(null);
      setStatus({ key, loading: true, error: null });
      setOpen(true);
      api
        .searchGraph(repoId, value, 15, { branch, commitSha })
        .then((r) => {
          if (requestId !== requestRef.current) return;
          setResultState({ key, results: r.results, hasSnapshot: Boolean(r.snapshot) });
          setStatus({ key, loading: false, error: null });
        })
        .catch((e) => {
          if (requestId === requestRef.current) {
            setResultState(null);
            setStatus({ key, loading: false, error: e instanceof Error ? e.message : "Search is unavailable" });
          }
        });
    },
    [repoId, branch, commitSha, disabled, scopeKey],
  );

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    setQuery(val);
    requestRef.current += 1;
    if (debounceRef.current) clearTimeout(debounceRef.current);
    setResultState(null);
    setStatus({ key: queryKey, loading: false, error: null });
    setOpen(false);
    if (!disabled && val.trim().length >= 2) {
      debounceRef.current = setTimeout(() => search(val), 250);
    }
  };

  const handleSelect = (nodeId: string) => {
    requestRef.current += 1;
    onSelect(nodeId);
    setOpen(false);
    setQuery("");
    setResultState(null);
  };

  const handleClear = () => {
    requestRef.current += 1;
    if (debounceRef.current) clearTimeout(debounceRef.current);
    setQuery("");
    setResultState(null);
    setStatus({ key: queryKey, loading: false, error: null });
    setOpen(false);
    inputRef.current?.focus();
  };

  return (
    <div className="relative">
      {/* Input */}
      <div
        className="flex items-center gap-2 rounded-md border px-3 py-1.5 transition-colors"
        style={{
          backgroundColor: "#FFFFFF",
          borderColor: open ? "var(--brand-primary)" : "var(--border-strong)",
          width: 240,
        }}
      >
        {loading ? (
          <Loader2 className="h-3.5 w-3.5 text-teal-500 animate-spin shrink-0" />
        ) : (
          <Search className="h-3.5 w-3.5 text-slate-500 shrink-0" />
        )}
        <input
          ref={inputRef}
          value={query}
          onChange={handleChange}
          onFocus={() => (results.length > 0 || error || hasSnapshot) && setOpen(true)}
          onBlur={() => setTimeout(() => setOpen(false), 150)}
          placeholder={disabled ? "No snapshot to search" : "Search nodes…"}
          className="bg-transparent text-xs text-slate-900 placeholder:text-slate-400 outline-none flex-1 min-w-0 disabled:opacity-50"
          aria-label="Search graph nodes"
          disabled={disabled}
        />
        {query && (
          <button onClick={handleClear} className="text-slate-600 hover:text-slate-400">
            <X className="h-3 w-3" />
          </button>
        )}
      </div>

      {/* Results dropdown */}
      {open && results.length > 0 && (
        <div
          className="absolute top-full mt-1 left-0 w-full z-50 rounded-md border shadow-xl overflow-hidden"
          style={{
            backgroundColor: "#FFFFFF",
            borderColor: "#CBD5E1",
            maxHeight: 280,
            overflowY: "auto",
          }}
        >
          {results.map((r) => {
            const meta = NODE_TYPE_META[r.type] ?? NODE_TYPE_META["file"];
            return (
              <button
                key={r.node_id}
                onMouseDown={() => handleSelect(r.node_id)}
                className="w-full flex items-center gap-2.5 px-3 py-2 text-left transition-colors hover:bg-slate-50"
              >
                <span
                  className="text-[10px] w-5 h-5 flex items-center justify-center rounded shrink-0"
                  style={{ backgroundColor: `${meta.color}20`, color: meta.color }}
                >
                  {meta.icon}
                </span>
                <div className="min-w-0">
                  <div className="text-xs text-slate-200 truncate">{r.label}</div>
                  {r.file_path && (
                    <div className="text-[10px] text-slate-500 font-mono truncate">
                      {r.file_path}
                    </div>
                  )}
                </div>
                <span
                  className="text-[9px] ml-auto shrink-0 px-1.5 py-0.5 rounded"
                  style={{ backgroundColor: `${meta.color}20`, color: meta.color }}
                >
                  {meta.label}
                </span>
              </button>
            );
          })}
        </div>
      )}

      {open && query.trim().length >= 2 && loading && (
        <div
          className="absolute top-full mt-1 left-0 w-full z-50 flex items-center gap-2 rounded-md border px-3 py-2 text-xs text-slate-500"
          style={{ backgroundColor: "#FFFFFF", borderColor: "#CBD5E1" }}
        >
          <Loader2 className="h-3 w-3 animate-spin text-teal-400" />
          Searching this snapshot…
        </div>
      )}

      {open && query.trim().length >= 2 && error && (
        <div
          className="absolute top-full mt-1 left-0 w-full z-50 rounded-md border border-amber-200 px-3 py-2 text-xs leading-relaxed text-amber-800"
          style={{ backgroundColor: "#FFFFFF", borderColor: "#CBD5E1" }}
        >
          Search is unavailable: {error}
        </div>
      )}

      {open && query.trim().length >= 2 && !loading && !error && resultState && !hasSnapshot && (
        <div
          className="absolute top-full mt-1 left-0 w-full z-50 rounded-md border px-3 py-2 text-xs leading-relaxed text-slate-500"
          style={{ backgroundColor: "#FFFFFF", borderColor: "#CBD5E1" }}
        >
          No analyzed snapshot is available for this branch. Sync or finish analysis, then try again.
        </div>
      )}

      {open && query.trim().length >= 2 && hasSnapshot && results.length === 0 && !loading && !error && (
        <div
          className="absolute top-full mt-1 left-0 w-full z-50 rounded-md border px-3 py-2 text-xs text-slate-500"
          style={{ backgroundColor: "#FFFFFF", borderColor: "#CBD5E1" }}
        >
          No nodes found for "{query}"
        </div>
      )}
    </div>
  );
}
