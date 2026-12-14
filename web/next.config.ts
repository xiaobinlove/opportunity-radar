import type { NextConfig } from "next";
import { execSync } from "node:child_process";
import pkg from "./package.json";

function resolveGitSha(): string {
  if (process.env.NEXT_PUBLIC_GIT_SHA) {
    return process.env.NEXT_PUBLIC_GIT_SHA;
  }
  try {
    return execSync("git rev-parse --short HEAD", {
      stdio: ["ignore", "pipe", "ignore"],
    })
      .toString()
      .trim();
  } catch {
    return "";
  }
}

const nextConfig: NextConfig = {
  output: "standalone",
  env: {
    NEXT_PUBLIC_APP_VERSION: process.env.NEXT_PUBLIC_APP_VERSION || pkg.version,
    NEXT_PUBLIC_GIT_SHA: resolveGitSha(),
  },
};

export default nextConfig;
