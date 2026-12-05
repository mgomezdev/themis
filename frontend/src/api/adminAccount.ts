import { api, detailOrStatus, makeRequest } from './client';
import type { Schemas } from './schemaTypes';

export type AdminAccount = Schemas['AdminAccountOut'];

const request = makeRequest(detailOrStatus);

export const getAdminAccount = () => request<AdminAccount>(api.GET('/api/v1/admin-account'));
export const setAdminPassword = (password: string) =>
  request<AdminAccount>(api.PUT('/api/v1/admin-account/password', { body: { password } }));
export const setAllowLocalLogin = (allow_local_login: boolean) =>
  request<AdminAccount>(api.PATCH('/api/v1/admin-account', { body: { allow_local_login } }));
