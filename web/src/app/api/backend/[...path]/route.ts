import { NextRequest, NextResponse } from "next/server";

export const dynamic = "force-dynamic";

type RouteContext = {
  params: Promise<{ path: string[] }>;
};

async function forwardRequest(req: NextRequest, context: RouteContext) {
  const { path } = await context.params;
  const baseUrl = (process.env.INTERNAL_API_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
  const encodedPath = path.map((seg) => encodeURIComponent(seg)).join("/");
  const search = req.nextUrl.search || "";
  const targetUrl = `${baseUrl}/${encodedPath}${search}`;

  const headers = new Headers();
  const contentType = req.headers.get("content-type");
  if (contentType) {
    headers.set("content-type", contentType);
  }

  const serverToken = (process.env.API_TOKEN || "").trim();
  const clientApiKey = req.headers.get("x-api-key");
  if (serverToken) {
    headers.set("authorization", `Bearer ${serverToken}`);
  } else if (clientApiKey) {
    headers.set("x-api-key", clientApiKey);
  }

  const method = req.method.toUpperCase();
  let body: BodyInit | undefined;
  if (!["GET", "HEAD"].includes(method)) {
    const rawBody = await req.text();
    if (rawBody) {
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

    const respText = await upstream.text();
    const respHeaders = new Headers();
    const upstreamContentType = upstream.headers.get("content-type") || "application/json";
    respHeaders.set("content-type", upstreamContentType);

    return new NextResponse(respText, {
      status: upstream.status,
      headers: respHeaders,
    });
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return NextResponse.json(
      {
        detail: "无法连接到 FastAPI 后端，请确认 API 服务已启动",
        upstream_error: detail,
      },
      { status: 502 }
    );
  }
}

export async function GET(req: NextRequest, context: RouteContext) {
  return forwardRequest(req, context);
}

export async function POST(req: NextRequest, context: RouteContext) {
  return forwardRequest(req, context);
}

export async function PATCH(req: NextRequest, context: RouteContext) {
  return forwardRequest(req, context);
}

export async function PUT(req: NextRequest, context: RouteContext) {
  return forwardRequest(req, context);
}

export async function DELETE(req: NextRequest, context: RouteContext) {
  return forwardRequest(req, context);
}
