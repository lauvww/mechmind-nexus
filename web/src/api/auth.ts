/** 认证接口。 */
import { http } from './http'
import type { User } from './types'

export interface LoginResult {
  access_token: string
  token_type: string
  user: User
}

export async function login(identifier: string, password: string): Promise<LoginResult> {
  const { data } = await http.post<LoginResult>('/auth/login', { identifier, password })
  return data
}

export async function register(
  email: string,
  password: string,
  username: string,
): Promise<LoginResult> {
  const { data } = await http.post<LoginResult>('/auth/register', { email, password, username })
  return data
}

export async function fetchMe(): Promise<User> {
  const { data } = await http.get<User>('/auth/me')
  return data
}

export async function changePassword(oldPassword: string, newPassword: string): Promise<void> {
  await http.post('/auth/change-password', {
    old_password: oldPassword,
    new_password: newPassword,
  })
}

export async function listUsers(): Promise<User[]> {
  const { data } = await http.get<{ users: User[] }>('/auth/users')
  return data.users
}

export async function updateUser(
  userId: number,
  payload: Partial<{ role: string; is_active: boolean; username: string; new_password: string }>,
): Promise<User> {
  const { data } = await http.patch<User>(`/auth/users/${userId}`, payload)
  return data
}
