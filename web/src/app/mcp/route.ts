import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const FORWARD_REQUEST_HEADERS = [
  "accept",
  "content-type",
  "authorization",
  "x-api-key",
  "mcp-session-id",
  "mcp-protocol-version",
  "last-event-id",
];

const FORWARD_RESPONSE_HEADERS = [
  "content-type",
  "mcp-session-id",
  "mcp-protocol-version",
  "www-authenticate",
  "cache-control",
];

async function proxyMcpRequest(req: NextRequest) {
  const baseUrl = (process.env.INTERNAL_API_URL || "http://127.0.0.1:8000").replace(
    /\/+$/,
    ""
  );
  const search = req.nextUrl.search || "";
  const targetUrl = `${baseUrl}/mcp${search}`;

  const headers = new Headers();
  for (const name of FORWARD_REQUEST_HEADERS) {
    const val = req.headers.get(name);
    if (val) {
      headers.set(name, val);
    }
  }

  const method = req.method.toUpperCase();
  let body: BodyInit | undefined;
  if (!["GET", "HEAD", "OPTIONS"].includes(method)) {
    const rawBody = await req.arrayBuffer();
    if (rawBody.byteLength > 0) {
      body = rawBody;
    }
  }

  try {
    const upstream = await fetch(targetUrl, {
      method,
      headers,
      body,
      cache: "no-store",
    });

    const respHeaders = new Headers();
    for (const name of FORWARD_RESPONSE_HEADERS) {
      const val = upstream.headers.get(name);
      if (val) {
        respHeaders.set(name, val);
      }
    }
    if (!respHeaders.has("content-type")) {
      respHeaders.set("content-type", "application/json");
    }

    return new Response(upstream.body, {
      status: upstream.status,
      headers: respHeaders,
    });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return NextResponse.json(
      {
        detail: "无法连接到 FastAPI MCP 后端，请确认 API 服务已启动",
        upstream_error: detail,
      },
      { status: 502 }
    );
  }
}

export async function GET(req: NextRequest) {
  return proxyMcpRequest(req);
}

export async function POST(req: NextRequest) {
  return proxyMcpRequest(req);
}

export async function DELETE(req: NextRequest) {
  return proxyMcpRequest(req);
}

export async function OPTIONS(req: NextRequest) {
  return proxyMcpRequest(req);
}
