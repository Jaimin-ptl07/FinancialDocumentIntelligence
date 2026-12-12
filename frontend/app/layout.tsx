import type { Metadata } from "next";
import { IBM_Plex_Mono, Inter } from "next/font/google";
import "./globals.css";
import { Suspense } from "react";
import { AuthGate } from "@/components/shell/AuthGate";
import { Providers } from "./providers";

// One sans for the whole interface (ADR-0028); figures use its tabular
// numerals. The mono face is for identifiers (CIN, ISIN, exchange codes)
// and code only.
const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
});

const plexMono = IBM_Plex_Mono({
  variable: "--font-plex-mono",
  subsets: ["latin"],
  weight: ["400", "500"],
});

export const metadata: Metadata = {
  title: "Financial Document Intelligence",
  description: "Read, extract, and verify figures from annual reports.",
};

// Stamps data-theme (and the sidebar's data-rail) on <html> before hydration, straight from
// localStorage. Runs synchronously in <head>, ahead of first paint, so a
// returning visitor with a saved preference never sees one theme flash to
// the other. No preference saved -> no attribute set -> the plain
// prefers-color-scheme media query in globals.css governs, same as before
// this toggle existed.
const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem("fdi-theme");if(t==="dark"||t==="light"){document.documentElement.setAttribute("data-theme",t);}var r=localStorage.getItem("fdi-rail");if(r==="collapsed"||r==="expanded"){document.documentElement.setAttribute("data-rail",r);}}catch(e){}})();`;

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html
      lang="en"
      className={`${inter.variable} ${plexMono.variable} h-full`}
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="min-h-full">
        <Providers>
          {/* AuthGate reads useSearchParams (the return address), which
              needs a Suspense boundary to keep pages prerenderable. */}
          <Suspense>
            <AuthGate>{children}</AuthGate>
          </Suspense>
        </Providers>
      </body>
    </html>
  );
}
