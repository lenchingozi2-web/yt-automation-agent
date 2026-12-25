import type { Metadata, Viewport } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "LenxiQ Studio",
  manifest: "/manifest.webmanifest",
  description: "Create, review, render, and upload YouTube videos from your LenxiQ workspace.",
  icons: {
    icon: [{ url: "/favicon.ico?v=2", sizes: "32x32" }, { url: "/icon-192.png?v=2", sizes: "192x192" }, { url: "/icon-512.png?v=2", sizes: "512x512" }],
    apple: "/apple-touch-icon.png?v=2",
  },
  appleWebApp: { capable: true, title: "LenxiQ Studio", statusBarStyle: "black-translucent" },
};
export const viewport: Viewport = { themeColor: "#090A0F", colorScheme: "dark" };

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
