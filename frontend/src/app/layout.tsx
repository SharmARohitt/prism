import type { Metadata } from "next";
import "./globals.css";
import { AppBackground } from "@/components/AppBackground";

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
    <html lang="en" className="dark">
      <body className="min-h-screen bg-[#07090c] text-foreground antialiased">
        <AppBackground />
        <main className="relative z-10 min-h-screen">{children}</main>
      </body>
    </html>
  );
}
