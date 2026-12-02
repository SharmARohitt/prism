import { Suspense } from "react";
import { Navbar } from "@/components/Navbar";
import { RepositoryProvider } from "@/components/RepositoryContext";

export default function RepositoryLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: { id: string };
}) {
  return (
    <Suspense fallback={<div className="px-4 py-6 text-sm text-prism-text-muted">Loading repository…</div>}>
      <RepositoryProvider repoId={params.id}>
        <div className="relative z-10">
          <Navbar />
          <main className="relative">{children}</main>
        </div>
      </RepositoryProvider>
    </Suspense>
  );
}
