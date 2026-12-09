import type { Metadata } from "next";
import { Geist, Geist_Mono, Noto_Sans_Gujarati } from "next/font/google";
import "./globals.css";

const sans = Geist({ subsets: ["latin"], variable: "--font-geist", display: "swap" });
const mono = Geist_Mono({ subsets: ["latin"], variable: "--font-geist-mono", display: "swap" });
// Gujarati script needs its own face: Geist has no Gujarati glyphs.
const gujarati = Noto_Sans_Gujarati({
  subsets: ["gujarati"],
  weight: ["400", "500", "600"],
  variable: "--font-gujarati",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Sahayak Voice — Gujarati voice agent for retail banking",
  description:
    "An outbound voice agent that calls bank customers in Gujarati, verifies them, explains account issues from ground-truth data and hands off to a human manager. LangGraph, OpenAI and Sarvam speech.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${sans.variable} ${mono.variable} ${gujarati.variable}`}>
      <body>{children}</body>
    </html>
  );
}
