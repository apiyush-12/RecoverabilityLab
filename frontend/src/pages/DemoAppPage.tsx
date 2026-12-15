import { useCallback, useEffect, useState } from 'react'
import {
  createOrder,
  downloadInvoice,
  listCustomers,
  listInvoices,
  listOrders,
} from '../api/demoApp'
import type { Customer, Invoice, Order, OrderStatus } from '../api/types'
import { EmptyState, ErrorState, Loading, SuccessState } from '../components/States'

const STATUSES: OrderStatus[] = ['pending', 'paid', 'shipped', 'cancelled']

type Tab = 'customers' | 'orders' | 'invoices'

export function DemoAppPage() {
  const [tab, setTab] = useState<Tab>('orders')
  const [customers, setCustomers] = useState<Customer[]>([])
  const [orders, setOrders] = useState<Order[]>([])
  const [invoices, setInvoices] = useState<Invoice[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const [customerId, setCustomerId] = useState<string>('')
  const [amount, setAmount] = useState('100.00')
  const [status, setStatus] = useState<OrderStatus>('pending')
  const [creating, setCreating] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const [downloading, setDownloading] = useState<number | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [c, o, i] = await Promise.all([listCustomers(), listOrders(), listInvoices()])
      setCustomers(c)
      setOrders(o)
      setInvoices(i)
      if (!customerId && c.length > 0) setCustomerId(String(c[0].id))
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setLoading(false)
    }
  }, [customerId])

  useEffect(() => {
    void load()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const submitOrder = async (event: React.FormEvent) => {
    event.preventDefault()
    setCreating(true)
    setFormError(null)
    setNotice(null)
    try {
      const created = await createOrder({
        customer_id: Number(customerId),
        total_amount: amount,
        status,
      })
      setNotice(
        `Order ${created.id} created with invoice ${created.invoice?.invoice_number ?? 'n/a'} (${created.invoice?.file_size_bytes ?? 0} byte PDF stored).`,
      )
      await load()
      setTab('orders')
    } catch (err) {
      setFormError((err as Error).message)
    } finally {
      setCreating(false)
    }
  }

  const download = async (invoice: Invoice) => {
    setDownloading(invoice.id)
    setError(null)
    try {
      await downloadInvoice(invoice.id, invoice.invoice_number)
    } catch (err) {
      setError(`Download failed: ${(err as Error).message}`)
    } finally {
      setDownloading(null)
    }
  }

  return (
    <section>
      <div className="workload-banner">
        Demonstration company workload — this is the invoice-management application that
        RecoverabilityLab protects, not RecoverabilityLab itself.
      </div>

      <div className="page-header">
        <div>
          <h1>Demo company application</h1>
          <p className="page-sub">Northwind Fictional Supplies — synthetic invoice data.</p>
        </div>
        <button type="button" onClick={() => void load()} disabled={loading}>
          {loading ? 'Refreshing…' : 'Refresh'}
        </button>
      </div>

      {notice && <SuccessState>{notice}</SuccessState>}
      {error && <ErrorState message={error} onRetry={() => void load()} />}
      {loading && orders.length === 0 && <Loading />}

      <div className="tabs">
        {(['customers', 'orders', 'invoices'] as Tab[]).map((value) => (
          <button
            key={value}
            type="button"
            className={tab === value ? 'tab active' : 'tab'}
            onClick={() => setTab(value)}
          >
            {value} ({value === 'customers' ? customers.length : value === 'orders' ? orders.length : invoices.length})
          </button>
        ))}
      </div>

      {tab === 'customers' &&
        (customers.length === 0 && !loading ? (
          <EmptyState message="No customers found. Run the seed command." />
        ) : (
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Name</th>
                <th>Email</th>
                <th>Created (UTC)</th>
              </tr>
            </thead>
            <tbody>
              {customers.map((customer) => (
                <tr key={customer.id}>
                  <td>{customer.id}</td>
                  <td>{customer.name}</td>
                  <td>{customer.email}</td>
                  <td>{customer.created_at}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}

      {tab === 'orders' && (
        <>
          <div className="panel">
            <h2>Create order</h2>
            <p className="page-sub">
              Creating an order also creates its invoice record and stores a real PDF in object
              storage.
            </p>
            <form className="form-grid" onSubmit={(event) => void submitOrder(event)}>
              <label>
                Customer
                <select value={customerId} onChange={(e) => setCustomerId(e.target.value)} required>
                  {customers.map((customer) => (
                    <option key={customer.id} value={customer.id}>
                      {customer.id} — {customer.name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Total amount (USD)
                <input
                  type="number"
                  min="0"
                  step="0.01"
                  value={amount}
                  onChange={(e) => setAmount(e.target.value)}
                  required
                />
              </label>
              <label>
                Status
                <select value={status} onChange={(e) => setStatus(e.target.value as OrderStatus)}>
                  {STATUSES.map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              {formError && <p className="form-error span-2">{formError}</p>}
              <div className="form-actions span-2">
                <button
                  type="submit"
                  className="primary"
                  disabled={creating || customers.length === 0}
                >
                  {creating ? 'Creating…' : 'Create order'}
                </button>
              </div>
            </form>
          </div>

          {orders.length === 0 && !loading ? (
            <EmptyState message="No orders found." />
          ) : (
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Customer</th>
                  <th>Total (USD)</th>
                  <th>Status</th>
                  <th>Created (UTC)</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((order) => (
                  <tr key={order.id}>
                    <td>{order.id}</td>
                    <td>{customers.find((c) => c.id === order.customer_id)?.name ?? order.customer_id}</td>
                    <td>{order.total_amount}</td>
                    <td>{order.status}</td>
                    <td>{order.created_at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}

      {tab === 'invoices' &&
        (invoices.length === 0 && !loading ? (
          <EmptyState message="No invoices found." />
        ) : (
          <table>
            <thead>
              <tr>
                <th>Invoice</th>
                <th>Order</th>
                <th>Object key</th>
                <th>Size</th>
                <th>Created (UTC)</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {invoices.map((invoice) => (
                <tr key={invoice.id}>
                  <td>{invoice.invoice_number}</td>
                  <td>{invoice.order_id}</td>
                  <td>
                    <code>{invoice.file_key}</code>
                  </td>
                  <td>{(invoice.file_size_bytes / 1024).toFixed(1)} KB</td>
                  <td>{invoice.created_at}</td>
                  <td>
                    <button
                      type="button"
                      onClick={() => void download(invoice)}
                      disabled={downloading === invoice.id}
                    >
                      {downloading === invoice.id ? 'Downloading…' : 'Download PDF'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        ))}
    </section>
  )
}
