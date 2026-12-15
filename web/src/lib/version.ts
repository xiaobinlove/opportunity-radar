export const APP_VERSION = process.env.NEXT_PUBLIC_APP_VERSION || "2.4.1";
export const APP_GIT_SHA = process.env.NEXT_PUBLIC_GIT_SHA || "";

export function formatAppVersion(apiVersion?: string | null): string {
  const ver = apiVersion || APP_VERSION;
  return ver.startsWith("v") ? ver : `v${ver}`;
}
