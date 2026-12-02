"use client";

import { usePathname } from "next/navigation";
import GradientASCII from "./GradientASCII";

/**
 * AppBackground — very subtle full-screen GradientASCII for inner pages.
 * Hidden on "/" (landing manages its own visual panel).
 * Sits under a mint/cyan ambient glow and a fine dot grid so the app feels
 * like an instrument panel without ever competing with the content.
 */
export function AppBackground() {
  const pathname = usePathname();

  if (pathname === "/") return null;

  return (
    <div className="pointer-events-none fixed inset-0 z-0" aria-hidden="true">
      <div className="absolute inset-0" style={{ opacity: 0.11 }}>
        <GradientASCII
          colors={["#060b12", "#0c1828", "#112236", "#172d48"]}
          shape="horizon"
          characters=" .:-"
          cellSize={22}
          density={0.45}
          glyphOpacity={0.5}
          glow={0}
          depthOfField={0}
          flicker={0.03}
          softness={0.85}
          scale={1.5}
          flow={0.2}
          speed={0.3}
          gradientOpacity={0.45}
          grain={0.03}
          variation={0}
          mouseInteraction={false}
          intro={false}
          lightMode={false}
        />
      </div>
      <div className="prism-page-ambient" />
      <div className="prism-dotgrid" />
      <div
        className="absolute inset-0"
        style={{
          background:
            "linear-gradient(180deg, rgba(6,8,11,0) 0%, rgba(6,8,11,0.45) 70%, rgba(6,8,11,0.92) 100%)",
        }}
      />
    </div>
  );
}
