import axios, { AxiosInstance } from 'axios'

const isServer = typeof window === 'undefined'
export const BASE = isServer
  ? (process.env.INTERNAL_API_URL || 'http://127.0.0.1:5000')
  : (process.env.NEXT_PUBLIC_API_URL || 'http://127.0.0.1:5000')

export const API_TOKEN = isServer
  ? (process.env.API_AUTH_TOKEN || process.env.NEXT_PUBLIC_API_KEY || '')
  : (process.env.NEXT_PUBLIC_API_KEY || '')

export const api: AxiosInstance = axios.create({
  baseURL: BASE,
  headers: API_TOKEN ? { 'X-API-Key': API_TOKEN } : undefined,
})

export default api
