import { Suspense } from "react";
import { Navbar } from "@/components/Navbar";
import { RepositoryProvider } from "@/components/RepositoryContext";

export default async function RepositoryLayout({
  children,
  params,
}: {
  children: React.ReactNode;
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return (
    <Suspense fallback={<div className="px-4 py-6 text-sm text-prism-text-muted">Loading repository…</div>}>
      <RepositoryProvider repoId={id}>
        <div className="relative z-10 min-h-screen">
          <Navbar />
          <main className="relative">{children}</main>
        </div>
      </RepositoryProvider>
    </Suspense>
  );
}
