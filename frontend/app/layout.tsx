import "./globals.css";
import type { Metadata } from "next";
import TopNav from "@/components/TopNav";

export const metadata: Metadata = {
  title: "Aeroindex | Indian Airfare Intelligence",
  description:
    "Real-time domestic airfare observations, market trends, and route-level analysis for India.",
};

export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en">
      <body>
        <TopNav />
        <main className="page-shell">{children}</main>
      </body>
    </html>
  );
}
