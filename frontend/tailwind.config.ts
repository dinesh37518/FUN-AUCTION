import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{js,ts,jsx,tsx,mdx}"],
  theme: {
    extend: {
      colors: {
        arena: {
          bg: "#090b10",
          panel: "#121722",
          gold: "#d7ad55",
          muted: "#8d96a8"
        }
      }
    }
  },
  plugins: []
};

export default config;
