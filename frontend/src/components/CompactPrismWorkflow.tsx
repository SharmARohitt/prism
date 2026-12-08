"use client";

import React from "react";
import { GitBranch, Code2, Network, Brain, Eye, Lock } from "lucide-react";

export default function CompactPrismWorkflow() {
  const steps = [
    { icon: GitBranch, label: "GitHub", bg: "#E8E8E8", color: "#1a1a1a" },
    { icon: Code2, label: "Index", bg: "#E8E8E8", color: "#1a1a1a" },
    { icon: Network, label: "Graph", bg: "#E8E8E8", color: "#1a1a1a" },
    { icon: Brain, label: "AI", bg: "#E8E8E8", color: "#1a1a1a" },
    { icon: Eye, label: "Evidence", bg: "#E8E8E8", color: "#1a1a1a" },
    { icon: Lock, label: "Review", bg: "#1a1a1a", color: "#FFFFFF" },
  ];

  return (
    <div className="w-full h-full flex items-center justify-center p-4">
      <div className="relative w-full max-w-xs">
        {/* Animated background glow */}
        <div className="absolute inset-0 bg-gradient-to-r from-black/5 via-black/8 to-black/5 rounded-3xl blur-2xl opacity-40 animate-pulse" />
        
        {/* Bubble diagram container */}
        <div className="relative bg-white/95 backdrop-blur-sm rounded-3xl border border-black/10 p-8 shadow-lg">
          {/* Central circle */}
          <div className="flex items-center justify-center mb-8">
            <div className="relative w-16 h-16">
              {/* Animated ring */}
              <div 
                className="absolute inset-0 rounded-full border-2 border-black/20" 
                style={{ 
                  animation: "spin 20s linear infinite"
                }} 
              />
              
              {/* Center circle */}
              <div className="absolute inset-2 rounded-full bg-gradient-to-br from-black to-black/80 flex items-center justify-center">
                <span className="text-white font-bold text-xs">CommitSense</span>
              </div>
            </div>
          </div>

          {/* Bubbles arranged in 2 rows */}
          <div className="space-y-3">
            {/* Top row - 3 bubbles */}
            <div className="flex justify-center gap-2">
              {steps.slice(0, 3).map((step, idx) => {
                const Icon = step.icon;
                return (
                  <div key={idx} className="flex flex-col items-center gap-1">
                    <div
                      className="w-14 h-14 rounded-full flex items-center justify-center transition-all hover:scale-110 duration-300 shadow-md hover:shadow-lg border-2"
                      style={{
                        backgroundColor: step.bg,
                        color: step.color,
                        borderColor: step.bg,
                      }}
                    >
                      <Icon className="w-5 h-5" />
                    </div>
                    <span className="text-xs font-medium text-black text-center leading-tight">
                      {step.label}
                    </span>
                  </div>
                );
              })}
            </div>

            {/* Bottom row - 3 bubbles */}
            <div className="flex justify-center gap-2">
              {steps.slice(3, 6).map((step, idx) => {
                const Icon = step.icon;
                return (
                  <div key={idx + 3} className="flex flex-col items-center gap-1">
                    <div
                      className="w-14 h-14 rounded-full flex items-center justify-center transition-all hover:scale-110 duration-300 shadow-md hover:shadow-lg border-2"
                      style={{
                        backgroundColor: step.bg,
                        color: step.color,
                        borderColor: step.bg,
                      }}
                    >
                      <Icon className="w-5 h-5" />
                    </div>
                    <span className="text-xs font-medium text-black text-center leading-tight">
                      {step.label}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Footer */}
          <div className="mt-6 pt-4 border-t border-black/10">
            <p className="text-[10px] text-black/60 text-center leading-relaxed font-medium">
              Repository → Intelligence Pipeline
            </p>
          </div>
        </div>

        <style>{`
          @keyframes spin {
            to { transform: rotate(360deg); }
          }
        `}</style>
      </div>
    </div>
  );
}
