"use client";

import React from "react";
import {
  GitBranch,
  Code2,
  Network,
  Brain,
  CheckCircle2,
  ArrowRight,
  Database,
  Zap,
  Eye,
  Lock,
} from "lucide-react";

export default function PRISMFlowchart() {
  return (
    <div className="w-full bg-gradient-to-b from-prism-bg via-white to-prism-bg-secondary py-16 px-6">
      <div className="max-w-6xl mx-auto">
        {/* Title */}
        <div className="text-center mb-16">
          <h2 className="text-4xl font-bold text-prism-forest mb-3">How CommitSense Works</h2>
          <p className="text-lg text-prism-text-muted">
            From repository to insights — a complete intelligence pipeline
          </p>
        </div>

        {/* Flowchart */}
        <div className="space-y-8">
          {/* Row 1: Input Sources */}
          <div className="flex flex-col md:flex-row items-center justify-between gap-6">
            {/* GitHub */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-blue-50 to-blue-100/50 border-2 border-blue-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <GitBranch className="w-6 h-6 text-blue-600" />
                  <h3 className="font-semibold text-blue-900">GitHub</h3>
                </div>
                <p className="text-sm text-blue-800">Public or Private Repository</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* Git Mirror */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-purple-50 to-purple-100/50 border-2 border-purple-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Database className="w-6 h-6 text-purple-600" />
                  <h3 className="font-semibold text-purple-900">Git Mirror</h3>
                </div>
                <p className="text-sm text-purple-800">Persistent Clone & Sync</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* Code Index */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-amber-50 to-amber-100/50 border-2 border-amber-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Code2 className="w-6 h-6 text-amber-600" />
                  <h3 className="font-semibold text-amber-900">Index</h3>
                </div>
                <p className="text-sm text-amber-800">Tree-sitter Parsing (11+ languages)</p>
              </div>
            </div>
          </div>

          {/* Row 2: Processing */}
          <div className="flex flex-col md:flex-row items-center justify-between gap-6">
            {/* Symbol Relationships */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-green-50 to-green-100/50 border-2 border-green-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Network className="w-6 h-6 text-green-600" />
                  <h3 className="font-semibold text-green-900">Build Graph</h3>
                </div>
                <p className="text-sm text-green-800">Functions, Classes, Dependencies</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* LLM Analysis */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-pink-50 to-pink-100/50 border-2 border-pink-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Brain className="w-6 h-6 text-pink-600" />
                  <h3 className="font-semibold text-pink-900">AI Analysis</h3>
                </div>
                <p className="text-sm text-pink-800">Ollama (Qwen2.5 7B)</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* Evidence Gathering */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-cyan-50 to-cyan-100/50 border-2 border-cyan-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Eye className="w-6 h-6 text-cyan-600" />
                  <h3 className="font-semibold text-cyan-900">Evidence</h3>
                </div>
                <p className="text-sm text-cyan-800">Link to Real Code (SHA, Line)</p>
              </div>
            </div>
          </div>

          {/* Row 3: Output */}
          <div className="flex flex-col md:flex-row items-center justify-between gap-6">
            {/* Security Review */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-red-50 to-red-100/50 border-2 border-red-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Lock className="w-6 h-6 text-red-600" />
                  <h3 className="font-semibold text-red-900">Security Review</h3>
                </div>
                <p className="text-sm text-red-800">Policy Engine (6 Review States)</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* Architecture Graph */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-indigo-50 to-indigo-100/50 border-2 border-indigo-300 rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <Zap className="w-6 h-6 text-indigo-600" />
                  <h3 className="font-semibold text-indigo-900">Architecture</h3>
                </div>
                <p className="text-sm text-indigo-800">Interactive Visualization</p>
              </div>
            </div>

            {/* Arrow */}
            <div className="hidden md:flex justify-center">
              <ArrowRight className="w-6 h-6 text-prism-sage" />
            </div>

            {/* Final Insight */}
            <div className="flex-1">
              <div className="bg-gradient-to-br from-prism-sage/10 to-prism-sage/20 border-2 border-prism-sage rounded-xl p-6 hover:shadow-lg transition">
                <div className="flex items-center gap-3 mb-2">
                  <CheckCircle2 className="w-6 h-6 text-prism-sage" />
                  <h3 className="font-semibold text-prism-forest">Insight Ready</h3>
                </div>
                <p className="text-sm text-prism-text-muted">Actionable Intelligence</p>
              </div>
            </div>
          </div>
        </div>

        {/* Key Benefits */}
        <div className="grid md:grid-cols-3 gap-6 mt-16">
          <div className="bg-white rounded-lg border border-prism-hairline p-6 shadow-sm hover:shadow-md transition">
            <div className="text-3xl font-bold text-prism-sage mb-2">1-Click</div>
            <p className="text-sm text-prism-text-muted">Connect any GitHub repo in seconds</p>
          </div>

          <div className="bg-white rounded-lg border border-prism-hairline p-6 shadow-sm hover:shadow-md transition">
            <div className="text-3xl font-bold text-prism-forest mb-2">∞ Reuse</div>
            <p className="text-sm text-prism-text-muted">Persistent analysis — no re-indexing needed</p>
          </div>

          <div className="bg-white rounded-lg border border-prism-hairline p-6 shadow-sm hover:shadow-md transition">
            <div className="text-3xl font-bold text-prism-gold mb-2">Evidence</div>
            <p className="text-sm text-prism-text-muted">Every claim links to real code</p>
          </div>
        </div>
      </div>
    </div>
  );
}
