export default function Loading() {
  return (
    <div className="mx-auto max-w-7xl space-y-4 px-4 py-6" aria-label="Loading commit evidence">
      <div className="h-7 w-36 animate-pulse rounded bg-white/[0.06]" />
      <div className="space-y-2 rounded-xl border border-white/[0.07] bg-white/[0.02] p-5">
        <div className="h-3 w-32 animate-pulse rounded bg-white/[0.06]" />
        <div className="h-6 w-3/4 animate-pulse rounded bg-white/[0.06]" />
        <div className="h-3 w-48 animate-pulse rounded bg-white/[0.06]" />
      </div>
      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_310px]">
        <div className="h-64 animate-pulse rounded-xl border border-white/[0.07] bg-white/[0.02]" />
        <div className="h-64 animate-pulse rounded-xl border border-white/[0.07] bg-white/[0.02]" />
      </div>
    </div>
  );
}
