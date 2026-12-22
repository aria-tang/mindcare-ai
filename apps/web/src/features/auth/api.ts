/** 认证 API（总文档 §12.3.1 / §20.6）。 */

import { apiRequest } from "../../lib/api/client";

export type Me = {
  public_id: string;
  nickname: string | null;
  status: string;
};

type TokenPair = {
  access_token: string;
  refresh_token: string;
  token_type: string;
};

export async function login(identifier: string, password: string): Promise<TokenPair> {
  return apiRequest<TokenPair>("/api/v1/auth/login", {
    method: "POST",
    auth: false,
    body: { identifier, password },
  });
}

export async function register(
  identifier: string,
  password: string,
  nickname?: string,
): Promise<TokenPair> {
  return apiRequest<TokenPair>("/api/v1/auth/register", {
    method: "POST",
    auth: false,
    body: { identifier, password, nickname: nickname || undefined },
  });
}

export async function fetchMe(): Promise<Me> {
  return apiRequest<Me>("/api/v1/me");
}

export async function logout(refreshToken: string): Promise<void> {
  await apiRequest<void>("/api/v1/auth/logout", {
    method: "POST",
    auth: false,
    body: { refresh_token: refreshToken },
  });
}
