import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "IPL Auction Arena",
  description: "Build Your Squad. Own The Auction. Chase The Trophy."
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
