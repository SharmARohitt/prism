"use client";

import Prism from "./Prism";

/**
 * AppBackground — single shared Prism background for the homepage and all
 * repository dashboard pages. Mounted once in the root layout behind UI.
 */
export function AppBackground() {
  return (
    <div
      className="pointer-events-none fixed inset-0 z-0 overflow-hidden"
      aria-hidden="true"
    >
      <div
        className="absolute inset-0"
        style={{
          opacity: 0.34,
          mixBlendMode: "screen",
          maskImage:
            "radial-gradient(ellipse 88% 82% at 50% 42%, rgba(0,0,0,1) 20%, rgba(0,0,0,0.5) 62%, transparent 100%)",
          WebkitMaskImage:
            "radial-gradient(ellipse 88% 82% at 50% 42%, rgba(0,0,0,1) 20%, rgba(0,0,0,0.5) 62%, transparent 100%)",
        }}
      >
        <Prism
          animationType="rotate"
          timeScale={0.28}
          height={3.6}
          baseWidth={5.6}
          scale={3.5}
          hueShift={0}
          colorFrequency={0.9}
          saturation={1.1}
          glow={0.85}
          noise={0.015}
          interactive={false}
        />
      </div>
    </div>
  );
}
