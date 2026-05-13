import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI \u79c1\u4eba\u7535\u53f0",
  description: "\u672c\u5730\u4e2a\u4eba\u4f7f\u7528\u7684 AI \u7535\u53f0 MVP",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
