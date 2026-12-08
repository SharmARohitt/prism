"use client";

import React from "react";
import { ArrowRight, Code2, Eye, Lock, Zap } from "lucide-react";
import { Button } from "@/components/ui/button";
import Link from "next/link";

export default function Hero() {
  return (
    <div className="relative overflow-hidden bg-gradient-to-b from-white via-prism-bg-secondary to-white">
      {/* Background gradient effect */}
      <div className="absolute inset-0 opacity-20">
        <div className="absolute top-0 left-1/4 w-96 h-96 bg-prism-primary/15 rounded-full mix-blend-multiply filter blur-3xl" />
        <div className="absolute top-20 right-1/4 w-96 h-96 bg-prism-rose/10 rounded-full mix-blend-multiply filter blur-3xl" />
        <div className="absolute -bottom-32 left-1/2 w-96 h-96 bg-prism-primary/8 rounded-full mix-blend-multiply filter blur-3xl" />
      </div>

      {/* Content */}
      <div className="relative mx-auto max-w-6xl px-6 py-20 sm:py-28">
        {/* Badge */}
        <div className="flex justify-center mb-8">
          <div className="inline-flex items-center gap-2 rounded-full border border-prism-primary/20 bg-prism-rose/10 px-4 py-2">
            <Zap className="w-4 h-4" style={{ color: "#8F233B" }} />
            <span className="text-xs font-medium" style={{ color: "var(--prism-text)" }}>Understand Code Changes with Evidence</span>
          </div>
        </div>

        {/* Main heading */}
        <div className="text-center mb-8">
          <h1 className="text-5xl sm:text-6xl lg:text-7xl font-bold mb-6" style={{ color: "var(--prism-text)" }}>
            Code Intelligence
            <br />
            <span className="bg-gradient-to-r from-prism-primary via-prism-primary-light to-prism-primary-dark bg-clip-text text-transparent">
              You Can Trust
            </span>
          </h1>
          <p className="text-lg sm:text-xl max-w-2xl mx-auto leading-relaxed" style={{ color: "var(--prism-text-secondary)" }}>
            CommitSense creates persistent understanding of your repository. Explain security risks. Prove your reviews with
            real code evidence.
          </p>
        </div>

        {/* CTA Buttons */}
        <div className="flex flex-col sm:flex-row gap-4 justify-center mb-16">
          <Button
            asChild
            size="lg"
            className="text-white rounded-full px-8"
            style={{ backgroundColor: "#8F233B" }}
          >
            <Link href="/repos">
              Explore Repositories
              <ArrowRight className="ml-2 w-4 h-4" />
            </Link>
          </Button>
          <Button
            variant="outline"
            size="lg"
            className="rounded-full px-8"
            style={{ borderColor: "#8F233B", color: "#8F233B" }}
          >
            View API Docs
          </Button>
        </div>

        {/* Features Grid */}
        <div className="grid md:grid-cols-4 gap-6 mb-20">
          {[
            {
              icon: Code2,
              title: "Git Mirror",
              description: "One clone, reused forever. Auto-updates.",
              color: "text-blue-600",
            },
            {
              icon: Eye,
              title: "AI Analysis",
              description: "Local LLM explanations (Ollama).",
              color: "text-purple-600",
            },
            {
              icon: Lock,
              title: "Security Review",
              description: "Policy engine with 6 review states.",
              color: "text-red-600",
            },
            {
              icon: Zap,
              title: "Evidence First",
              description: "Every finding links to real code.",
              color: "text-amber-600",
            },
          ].map((feature, idx) => {
            const Icon = feature.icon;
            return (
              <div
                key={idx}
                className="rounded-xl border p-6 transition"
                style={{
                  borderColor: "var(--prism-border)",
                  backgroundColor: "rgba(243, 229, 232, 0.2)"
                }}
              >
                <Icon className={`w-6 h-6 ${feature.color} mb-3`} />
                <h3 className="font-semibold mb-2" style={{ color: "var(--prism-text)" }}>{feature.title}</h3>
                <p className="text-sm" style={{ color: "var(--prism-text-secondary)" }}>{feature.description}</p>
              </div>
            );
          })}
        </div>

        {/* Stats */}
        <div className="grid md:grid-cols-3 gap-8 py-12" style={{ borderTop: "1px solid var(--prism-border)", borderBottom: "1px solid var(--prism-border)" }}>
          {[
            { number: "11+", label: "Languages Supported" },
            { number: "∞", label: "Repository Storage" },
            { number: "0ms", label: "Cold Start" },
          ].map((stat, idx) => (
            <div key={idx} className="text-center">
              <div className="text-4xl font-bold bg-gradient-to-r from-prism-primary to-prism-primary-light bg-clip-text text-transparent mb-2">
                {stat.number}
              </div>
              <p className="text-sm" style={{ color: "var(--prism-text-secondary)" }}>{stat.label}</p>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
