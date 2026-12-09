"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useLive } from "@/lib/useLive";

const NAV_ITEMS = [
  { href: "/", label: "Assistant" },
  { href: "/fares", label: "Live Fares" },
  { href: "/trends", label: "Trends" },
  { href: "/indices", label: "Price Indices" },
  { href: "/distribution", label: "Distribution" },
  { href: "/health", label: "Collection Health" },
];

export default function TopNav() {
  const pathname = usePathname();
  const live = useLive(() => {});

  return (
    <header className="topnav">
      <div className="topnav-inner">
        <Link href="/" className="brand-link">
          <span className="brand-mark" aria-hidden="true">✈</span>
          <span>
            AERO<span className="brand-light">INDEX</span>
          </span>
        </Link>

        <nav className="topnav-links" aria-label="Primary navigation">
          {NAV_ITEMS.map((item) => {
            const active =
              item.href === "/"
                ? pathname === "/" || pathname.startsWith("/route/")
                : pathname === item.href;
            return (
              <Link
                key={item.href}
                href={item.href}
                className={`topnav-link ${active ? "active" : ""}`}
                aria-current={active ? "page" : undefined}
              >
                {item.label}
              </Link>
            );
          })}
        </nav>

        <span className={`top-status ${live ? "is-live" : ""}`}>
          <i />
          {live ? "LIVE STREAM" : "CONNECTING"}
        </span>
      </div>
    </header>
  );
}
