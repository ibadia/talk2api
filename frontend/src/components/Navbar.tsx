"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Bot,
  ExternalLink,
  FileCode2,
  LogIn,
  LogOut,
  MessageSquare,
  Sliders,
  User,
} from "lucide-react";
import { BACKEND_URL } from "@/lib/api";
import { useAuth } from "@/lib/auth";

const NAV_ITEMS = [
  { href: "/", label: "Chat & Workflows", icon: MessageSquare },
  { href: "/config", label: "Prompt & Grants", icon: Sliders },
  { href: "/specs", label: "Spec Importer", icon: FileCode2 },
  { href: "/health", label: "Health", icon: Activity },
];

export function Navbar() {
  const pathname = usePathname();
  const router = useRouter();
  const { session, hydrated, logout } = useAuth();

  const handleLogout = () => {
    logout();
    router.push("/login");
  };

  return (
    <header className="sticky top-0 z-40 border-b border-slate-800/90 bg-slate-950/90 backdrop-blur-md">
      <div className="mx-auto flex h-14 max-w-[1600px] items-center justify-between gap-4 px-4 sm:px-6">
        {/* Left: Brand & Navigation */}
        <div className="flex items-center gap-6 min-w-0">
          <Link
            href="/"
            className="flex items-center gap-2.5 shrink-0 group focus:outline-none"
          >
            <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-cyan-500/15 border border-cyan-500/30 text-cyan-400 group-hover:bg-cyan-500/20 transition-colors">
              <Bot className="h-4 w-4" />
            </span>
            <div className="flex flex-col leading-none">
              <span className="text-sm font-semibold tracking-tight text-slate-100">
                Chatbotify Workbench
              </span>
              <span className="text-[10px] font-mono text-slate-500 hidden sm:inline">
                OpenAPI Agent Studio
              </span>
            </div>
          </Link>

          <nav className="flex items-center gap-1 overflow-x-auto">
            {NAV_ITEMS.map((item) => {
              const Icon = item.icon;
              const active =
                item.href === "/"
                  ? pathname === "/"
                  : pathname.startsWith(item.href);
              return (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium whitespace-nowrap transition-colors ${
                    active
                      ? "bg-slate-800 text-cyan-300 border border-slate-700/80"
                      : "text-slate-400 hover:text-slate-100 hover:bg-slate-900 border border-transparent"
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  <span>{item.label}</span>
                </Link>
              );
            })}
          </nav>
        </div>

        {/* Right: External Links & Auth */}
        <div className="flex items-center gap-2 shrink-0">
          <div className="hidden lg:flex items-center gap-1.5 mr-2 pr-3 border-r border-slate-800">
            <a
              href={`${BACKEND_URL}/admin/`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-slate-700 hover:text-white transition-colors"
            >
              <span>Django Admin</span>
              <ExternalLink className="h-3 w-3 text-slate-500" />
            </a>
            <a
              href={`${BACKEND_URL}/docs/`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-slate-700 hover:text-white transition-colors"
            >
              <span>Swagger Docs</span>
              <ExternalLink className="h-3 w-3 text-slate-500" />
            </a>
          </div>

          {!hydrated ? (
            <div className="h-7 w-28 rounded-md bg-slate-900 animate-pulse" />
          ) : session ? (
            <div className="flex items-center gap-2">
              <div className="flex items-center gap-1.5 rounded-md border border-slate-800 bg-slate-900/90 px-2.5 py-1 text-xs">
                <User className="h-3.5 w-3.5 text-cyan-400" />
                <span className="max-w-[160px] truncate font-mono text-slate-200">
                  {session.user.email}
                </span>
                {session.user.is_staff && (
                  <span className="rounded bg-cyan-500/15 px-1.5 py-0.5 text-[10px] font-medium text-cyan-300">
                    staff
                  </span>
                )}
              </div>
              <button
                type="button"
                onClick={handleLogout}
                className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:border-rose-500/40 hover:bg-rose-500/10 hover:text-rose-200 transition-colors"
              >
                <LogOut className="h-3.5 w-3.5" />
                <span className="hidden sm:inline">Sign Out</span>
              </button>
            </div>
          ) : (
            <div className="flex items-center gap-2">
              <Link
                href="/login"
                className="inline-flex items-center gap-1.5 rounded-md bg-cyan-500 px-3 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400 transition-colors"
              >
                <LogIn className="h-3.5 w-3.5" />
                <span>Sign In</span>
              </Link>
              <Link
                href="/signup"
                className="hidden sm:inline-flex items-center rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 transition-colors"
              >
                Sign Up
              </Link>
            </div>
          )}
        </div>
      </div>

      {/* Compact external links row on smaller screens */}
      <div className="flex lg:hidden items-center justify-end gap-2 border-t border-slate-900 px-4 py-1.5 bg-slate-950/80 text-[11px]">
        <a
          href={`${BACKEND_URL}/admin/`}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-slate-400 hover:text-cyan-300"
        >
          <span>Django Admin</span>
          <ExternalLink className="h-3 w-3" />
        </a>
        <span className="text-slate-700">·</span>
        <a
          href={`${BACKEND_URL}/docs/`}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-slate-400 hover:text-cyan-300"
        >
          <span>Swagger Docs</span>
          <ExternalLink className="h-3 w-3" />
        </a>
      </div>
    </header>
  );
}
