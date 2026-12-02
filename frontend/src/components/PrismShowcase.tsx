"use client";

import { Component, type ReactNode, useEffect, useState } from "react";
import dynamic from "next/dynamic";
import PrismDiagram from "./PrismDiagram";

const PrismModel3D = dynamic(() => import("./PrismModel3D"), { ssr: false });

class SceneBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (this.state.failed) return this.props.fallback;
    return this.props.children;
  }
}

function supportsWebGL(): boolean {
  try {
    const canvas = document.createElement("canvas");
    const gl = canvas.getContext("webgl2") || canvas.getContext("webgl");
    return Boolean(gl);
  } catch {
    return false;
  }
}

/**
 * PrismShowcase — mounts the WebGL prism once the client confirms WebGL.
 * Until then (and on any 3D failure) the self-contained 2D diagram renders,
 * so the hero never shows an empty panel.
 */
export default function PrismShowcase() {
  const [mounted, setMounted] = useState(false);
  const [webgl, setWebgl] = useState(false);

  useEffect(() => {
    setWebgl(supportsWebGL());
    setMounted(true);
  }, []);

  if (!mounted || !webgl) return <PrismDiagram />;

  return (
    <SceneBoundary fallback={<PrismDiagram />}>
      <PrismModel3D />
    </SceneBoundary>
  );
}
