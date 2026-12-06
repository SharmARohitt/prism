"use client";

import { useRef, useState, useEffect } from "react";
import { ArrowRight, Github, Loader2, AlertCircle } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import Link from "next/link";

export default function PremiumHero() {
  const inputRef = useRef<HTMLInputElement>(null);
  const [url, setUrl] = useState("");
  const [isValidating, setIsValidating] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setUrl(e.target.value);
    if (error) setError(null);
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = url.trim();

    if (!trimmed) {
      setError("Please enter a repository URL");
      return;
    }

    if (!trimmed.includes("github.com")) {
      setError("Currently supports GitHub repositories");
      return;
    }

    setIsValidating(true);
    // Simulate validation
    setTimeout(() => {
      setIsValidating(false);
      // Navigate would happen here
    }, 500);
  };

  return (
    <div className="relative overflow-hidden bg-gradient-to-b from-white via-prism-bg to-white py-24 sm:py-32">
      {/* Background accents */}
      <div className="absolute inset-0 opacity-40">
        <div className="absolute top-0 left-1/4 w-96 h-96 bg-prism-primary/5 rounded-full mix-blend-multiply filter blur-3xl" />
        <div className="absolute top-20 right-1/3 w-80 h-80 bg-prism-rose-accent/8 rounded-full mix-blend-multiply filter blur-3xl" />
        <div className="absolute -bottom-32 left-1/2 w-96 h-96 bg-prism-primary/4 rounded-full mix-blend-multiply filter blur-3xl" />
      </div>

      {/* Content */}
      <div className="relative mx-auto max-w-4xl px-6">
        {/* Badge */}
        <div className="flex justify-center mb-8">
          <div className="inline-flex items-center gap-2 rounded-full border border-prism-border px-4 py-2 bg-gradient-to-r from-prism-bg to-prism-rose/20">
            <div className="w-2 h-2 bg-prism-primary rounded-full animate-pulse" />
            <span className="text-xs font-semibold text-prism-text">Premium Repository Intelligence</span>
          </div>
        </div>

        {/* Headline */}
        <h1 className="text-5xl sm:text-6xl lg:text-7xl font-bold text-center text-prism-text mb-6 leading-tight">
          Understand Your
          <br />
          <span className="prism-gradient-text">Code Changes</span>
        </h1>

        {/* Subheadline */}
        <p className="text-lg sm:text-xl text-prism-text-secondary text-center max-w-2xl mx-auto mb-12 leading-relaxed">
          Persistent repository intelligence with evidence-backed security analysis. Connect GitHub, get architecture insights instantly.
        </p>

        {/* Repository Input Card */}
        <div className="prism-hero p-8 sm:p-10 mx-auto max-w-2xl mb-12">
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="flex flex-col sm:flex-row gap-3">
              <div className="flex-1 relative">
                <div className="absolute left-4 top-1/2 -translate-y-1/2 text-prism-text-muted">
                  <Github className="w-5 h-5" />
                </div>
                <Input
                  ref={inputRef}
                  type="text"
                  placeholder="github.com/owner/repository"
                  value={url}
                  onChange={handleInputChange}
                  className="pl-12 pr-4 py-3 border-prism-border bg-white text-prism-text placeholder:text-prism-text-muted focus:border-prism-primary focus:ring-2 focus:ring-prism-primary/10"
                />
              </div>
              <Button
                type="submit"
                disabled={isValidating}
                className="bg-prism-primary hover:bg-prism-primary-dark text-white px-8 py-3 rounded-lg transition-colors inline-flex items-center justify-center gap-2 whitespace-nowrap"
              >
                {isValidating ? (
                  <>
                    <Loader2 className="w-4 h-4 animate-spin" />
                    Analyzing...
                  </>
                ) : (
                  <>
                    Analyze
                    <ArrowRight className="w-4 h-4" />
                  </>
                )}
              </Button>
            </div>

            {error && (
              <div className="flex items-center gap-2 text-sm text-prism-primary bg-prism-rose/40 border border-prism-primary/20 rounded-lg px-4 py-2">
                <AlertCircle className="w-4 h-4 shrink-0" />
                {error}
              </div>
            )}

            <p className="text-xs text-prism-text-muted">
              Connect any public or private GitHub repository. Persistent analysis means you only index once.
            </p>
          </form>
        </div>

        {/* Features Grid */}
        <div className="grid md:grid-cols-3 gap-6 max-w-3xl mx-auto">
          {[
            {
              icon: "🔍",
              title: "Smart Indexing",
              description: "Persistent Git mirror with incremental updates"
            },
            {
              icon: "🏗️",
              title: "Architecture Maps",
              description: "Interactive visualization of code structure"
            },
            {
              icon: "🔐",
              title: "Security Review",
              description: "Evidence-backed policy engine for audits"
            }
          ].map((feature, idx) => (
            <div
              key={idx}
              className="prism-surface p-6 hover:shadow-md transition-all"
            >
              <div className="text-3xl mb-3">{feature.icon}</div>
              <h3 className="font-semibold text-prism-text mb-1">{feature.title}</h3>
              <p className="text-sm text-prism-text-muted">{feature.description}</p>
            </div>
          ))}
        </div>

        {/* CTA Links */}
        <div className="flex flex-wrap justify-center gap-4 mt-12 pt-8 border-t border-prism-border">
          <Link href="/docs" className="text-sm font-medium text-prism-primary hover:text-prism-primary-dark transition-colors">
            View Documentation →
          </Link>
          <span className="text-prism-border-light">|</span>
          <Link href="https://github.com" className="text-sm font-medium text-prism-primary hover:text-prism-primary-dark transition-colors">
            GitHub →
          </Link>
        </div>
      </div>
    </div>
  );
}
