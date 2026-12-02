"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  api,
  type BranchInfo,
  type BranchListResponse,
  type Repository,
} from "@/lib/api";
import { isUsableBranch, normalizeSelectedBranch } from "@/lib/branchSelection";

interface RepositoryContextValue {
  repoId: string;
  repo: Repository | null;
  branches: BranchInfo[];
  selectedBranch: string | null;
  loading: boolean;
  selecting: boolean;
  error: string | null;
  refresh: () => Promise<void>;
  selectBranch: (branch: string) => Promise<void>;
}

const RepositoryContext = createContext<RepositoryContextValue | null>(null);

function withSelectedBranch(
  data: BranchListResponse,
  selectedBranch: string | null,
): BranchListResponse {
  return {
    ...data,
    selected_branch: selectedBranch,
    branches: data.branches.map((branch) => ({
      ...branch,
      roles: branch.roles.filter((role) => role !== "selected").concat(
        branch.name === selectedBranch ? ["selected" as const] : [],
      ),
    })),
  };
}

export function RepositoryProvider({
  repoId,
  children,
}: {
  repoId: string;
  children: React.ReactNode;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const routeBranch = searchParams.get("branch");
  const [repo, setRepo] = useState<Repository | null>(null);
  const [branchData, setBranchData] = useState<BranchListResponse | null>(null);
  const [selectedBranch, setSelectedBranch] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [selecting, setSelecting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const requestRef = useRef(0);
  const routeVersionRef = useRef(0);
  const observedRouteRef = useRef(routeBranch);
  const canonicalRouteRef = useRef<string | null | undefined>(undefined);
  const routeBranchRef = useRef(routeBranch);
  const branchDataRef = useRef<BranchListResponse | null>(null);
  const selectedBranchRef = useRef<string | null>(null);
  const loadingRef = useRef(true);
  const replaceBranchInUrlRef = useRef<(branch: string | null) => void>(() => undefined);

  routeBranchRef.current = routeBranch;
  branchDataRef.current = branchData;
  selectedBranchRef.current = selectedBranch;
  loadingRef.current = loading;
  if (observedRouteRef.current !== routeBranch) {
    const pendingCanonical = canonicalRouteRef.current;
    if (!(pendingCanonical !== undefined && routeBranch === observedRouteRef.current)) {
      if (routeBranch !== pendingCanonical) routeVersionRef.current += 1;
      canonicalRouteRef.current = undefined;
      observedRouteRef.current = routeBranch;
    }
  }

  const replaceBranchInUrl = useCallback(
    (branch: string | null) => {
      if ((searchParams.get("branch") ?? null) === branch) return;
      const params = new URLSearchParams(searchParams.toString());
      if (branch) params.set("branch", branch);
      else params.delete("branch");
      const query = params.toString();
      canonicalRouteRef.current = branch;
      router.replace(`${pathname}${query ? `?${query}` : ""}`, { scroll: false });
    },
    [pathname, router, searchParams],
  );
  replaceBranchInUrlRef.current = replaceBranchInUrl;

  const persistSelection = useCallback(
    async (branch: string, requestId: number, routeVersion: number) => {
      setSelecting(true);
      try {
        const selection = await api.selectBranch(repoId, branch);
        const nextBranches = await api.listBranches(repoId);
        if (requestId !== requestRef.current || routeVersion !== routeVersionRef.current) return;

        const normalized = normalizeSelectedBranch({
          branches: nextBranches.branches,
          routeBranch: branch,
          storedBranch: selection.selected_branch,
          listedBranch: nextBranches.selected_branch,
          defaultBranch: nextBranches.default_branch,
        });
        const nextData = withSelectedBranch(nextBranches, normalized);
        selectedBranchRef.current = normalized;
        setSelectedBranch(normalized);
        setBranchData(nextData);
        setRepo((current) =>
          current
            ? {
                ...current,
                selected_branch: normalized,
                production_branch: selection.production_branch,
                security_review_branch: selection.security_review_branch,
              }
            : current,
        );
        replaceBranchInUrlRef.current(normalized);
        setError(null);
      } catch (selectionError) {
        if (requestId === requestRef.current && routeVersion === routeVersionRef.current) {
          setError(
            selectionError instanceof Error ? selectionError.message : "Failed to switch branch",
          );
          replaceBranchInUrlRef.current(selectedBranchRef.current);
          throw selectionError;
        }
      } finally {
        if (requestId === requestRef.current && routeVersion === routeVersionRef.current) {
          setSelecting(false);
        }
      }
    },
    [repoId],
  );

  const refresh = useCallback(async () => {
    const requestId = ++requestRef.current;
    const routeVersion = routeVersionRef.current;
    setLoading(true);
    setSelecting(false);
    setError(null);
    try {
      const [nextRepo, nextBranches] = await Promise.all([
        api.getRepo(repoId),
        api.listBranches(repoId),
      ]);
      if (requestId !== requestRef.current || routeVersion !== routeVersionRef.current) return;

      const normalized = normalizeSelectedBranch({
        branches: nextBranches.branches,
        routeBranch: routeBranchRef.current,
        storedBranch: nextRepo.selected_branch,
        listedBranch: nextBranches.selected_branch,
        defaultBranch: nextRepo.default_branch || nextBranches.default_branch,
      });
      const nextData = withSelectedBranch(nextBranches, normalized);
      selectedBranchRef.current = normalized;
      setSelectedBranch(normalized);
      setRepo({ ...nextRepo, selected_branch: normalized });
      setBranchData(nextData);
      if ((routeBranchRef.current ?? null) !== normalized) {
        replaceBranchInUrlRef.current(normalized);
      }

      // The backend has no clear-selection operation, so an empty or stale
      // stored value is repaired by selecting the normalized accessible branch.
      if (normalized && normalized !== nextRepo.selected_branch) {
        try {
          await persistSelection(normalized, requestId, routeVersion);
        } catch {
          // Keep the normalized local selection and surface the persistence error.
        }
      }
    } catch (loadError) {
      if (requestId === requestRef.current && routeVersion === routeVersionRef.current) {
        setError(loadError instanceof Error ? loadError.message : "Failed to load repository");
      }
    } finally {
      if (requestId === requestRef.current && routeVersion === routeVersionRef.current) {
        setLoading(false);
      }
    }
  }, [persistSelection, repoId]);

  const selectBranch = useCallback(
    async (branch: string) => {
      const target = branchDataRef.current?.branches.find((item) => item.name === branch);
      if (!isUsableBranch(target)) {
        const message = "That branch is unknown, deleted, or inaccessible.";
        setError(message);
        throw new Error(message);
      }
      const requestId = ++requestRef.current;
      setError(null);
      await persistSelection(branch, requestId, routeVersionRef.current);
    },
    [persistSelection],
  );

  useEffect(() => {
    setRepo(null);
    setBranchData(null);
    branchDataRef.current = null;
    setSelectedBranch(null);
    selectedBranchRef.current = null;
    setLoading(true);
    loadingRef.current = true;
    setSelecting(false);
    setError(null);
    void refresh();
  }, [refresh, repoId]);

  // A route change is a new user intent. It supersedes any in-flight selection
  // or refresh, and unknown/empty values are rewritten to the global selection.
  useEffect(() => {
    if (loadingRef.current || !branchDataRef.current) return;
    const current = selectedBranchRef.current;
    const requested = routeBranchRef.current;
    const routeIsUsable = branchDataRef.current.branches.some(
      (branch) => branch.name === requested && isUsableBranch(branch),
    );
    if (requested && routeIsUsable) {
      if (requested !== current) void selectBranch(requested).catch(() => undefined);
    } else if (requested !== current) {
      requestRef.current += 1;
      setSelecting(false);
      replaceBranchInUrlRef.current(current);
    }
  }, [repoId, routeBranch, selectBranch]);

  const value = useMemo<RepositoryContextValue>(
    () => ({
      repoId,
      repo,
      branches: branchData?.branches ?? [],
      selectedBranch,
      loading,
      selecting,
      error,
      refresh,
      selectBranch,
    }),
    [repoId, repo, branchData, selectedBranch, loading, selecting, error, refresh, selectBranch],
  );

  return (
    <RepositoryContext.Provider value={value}>{children}</RepositoryContext.Provider>
  );
}

export function useRepository() {
  const context = useContext(RepositoryContext);
  if (!context) throw new Error("useRepository must be used inside RepositoryProvider");
  return context;
}
