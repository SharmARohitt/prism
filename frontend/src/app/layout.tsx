import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "PRISM — Persistent Repository Intelligence & Security Mapping",
  description: "Understand the change. Explain the risk. Prove the review.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-background text-foreground antialiased">
        <main className="relative z-10 min-h-screen">{children}</main>
      </body>
    </html>
  );
}
