"use client";

import React, { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft } from "lucide-react";

export interface StickyBackLink {
  href: string;
  label: string;
  onClick?: () => void;
}

interface StickyPageHeaderProps {
  title: string;
  titleIcon?: React.ReactNode;
  subtitle?: React.ReactNode;
  backLink?: StickyBackLink;
  actions?: React.ReactNode;
  bottomSlot?: React.ReactNode;
}

export function StickyPageHeader({
  title,
  titleIcon,
  subtitle,
  backLink,
  actions,
  bottomSlot,
}: StickyPageHeaderProps) {
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const [isScrolled, setIsScrolled] = useState(false);

  useEffect(() => {
    const sentinel = sentinelRef.current;
    if (!sentinel) return;
    const observer = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        if (entry) {
          setIsScrolled(!entry.isIntersecting);
        }
      },
      { threshold: 0 }
    );
    observer.observe(sentinel);
    return () => observer.disconnect();
  }, []);

  return (
    <>
      <div ref={sentinelRef} aria-hidden="true" className="h-px w-full" />
      <header
        className={`sticky top-0 z-30 -mx-4 sm:-mx-6 lg:-mx-8 px-4 sm:px-6 lg:px-8 transition-[background-color,border-color,padding,box-shadow] duration-150 ease-out ${
          isScrolled
            ? "bg-[#0B111E]/95 backdrop-blur-md border-b border-slate-800/90 shadow-[0_8px_24px_rgba(2,6,23,0.45)] py-3"
            : "bg-[#080C14]/0 border-b border-transparent pt-5 lg:pt-7 pb-4"
        }`}
      >
        <div className="space-y-2.5">
          {backLink && (
            <div>
              <Link
                href={backLink.href}
                onClick={backLink.onClick}
                className="inline-flex items-center gap-1.5 text-[13px] font-medium text-slate-400 hover:text-emerald-300 transition-colors"
              >
                <ArrowLeft className="w-3.5 h-3.5 shrink-0" />
                <span>{backLink.label}</span>
              </Link>
            </div>
          )}

          <div className="flex flex-col md:flex-row md:items-center justify-between gap-3">
            <div className="min-w-0">
              <h1
                className={`font-bold tracking-tight text-white flex items-center gap-2 transition-[font-size] duration-150 ${
                  isScrolled ? "text-lg sm:text-xl" : "text-2xl"
                }`}
              >
                {titleIcon}
                <span className="truncate">{title}</span>
              </h1>
              {subtitle && (
                <div
                  className={`text-sm text-slate-400 mt-1 ${
                    isScrolled ? "hidden md:block truncate" : ""
                  }`}
                >
                  {subtitle}
                </div>
              )}
            </div>

            {actions && (
              <div className="flex flex-wrap items-center gap-2 shrink-0">
                {actions}
              </div>
            )}
          </div>

          {bottomSlot && <div>{bottomSlot}</div>}
        </div>
      </header>
    </>
  );
}
