import { DEMO_API_BASE_URL, request } from './client'
import type { Customer, DemoHealth, Invoice, Order, OrderDetail, OrderStatus } from './types'

const api = <T>(path: string, init?: RequestInit) =>
  request<T>(DEMO_API_BASE_URL, path, init)

export const getDemoHealth = () => api<DemoHealth>('/health')

export const listCustomers = () => api<Customer[]>('/customers')

export const listOrders = () => api<Order[]>('/orders')

export const getOrder = (orderId: number) => api<OrderDetail>(`/orders/${orderId}`)

export const createOrder = (payload: {
  customer_id: number
  total_amount: string
  status: OrderStatus
}) => api<OrderDetail>('/orders', { method: 'POST', body: JSON.stringify(payload) })

export const listInvoices = () => api<Invoice[]>('/invoices')

export const invoiceDownloadUrl = (invoiceId: number) =>
  `${DEMO_API_BASE_URL}/invoices/${invoiceId}/download`

export async function downloadInvoice(invoiceId: number, invoiceNumber: string): Promise<void> {
  const response = await fetch(invoiceDownloadUrl(invoiceId))
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (typeof body?.detail === 'string') detail = body.detail
    } catch {
      /* non-JSON error body */
    }
    throw new Error(detail)
  }
  const blob = await response.blob()
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${invoiceNumber}.pdf`
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  URL.revokeObjectURL(url)
}
