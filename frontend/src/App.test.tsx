// TEST-ONLY: the backend is simulated as unreachable to check that the
// console degrades to error states instead of crashing.
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import App from './App'

beforeAll(() => {
  class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  vi.stubGlobal('ResizeObserver', ResizeObserverStub)
})

afterEach(() => cleanup())

function renderAt(path: string) {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
  return render(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  )
}

describe('console with the backend unreachable', () => {
  it('renders the shell and grouped navigation', async () => {
    renderAt('/')
    expect(await screen.findByText('Workspace', {}, { timeout: 5000 })).toBeTruthy()
    expect(screen.getByText('Intelligence')).toBeTruthy()
    expect(screen.getByRole('link', { name: /Verification Scheduler/ })).toBeTruthy()
    expect(await screen.findByText(/unreachable/)).toBeTruthy()
  })

  it.each([
    ['/', /did not respond|Partially unavailable/],
    ['/backups', /Cannot reach/],
    ['/jobs', /Cannot reach/],
    ['/models', /Cannot reach/],
    ['/risk', /Cannot reach/],
    ['/evaluation', /Unavailable/],
    ['/scheduling', /Cannot reach/],
  ])('%s shows an error state', async (path, message) => {
    renderAt(path)
    // Generous timeout: the first visit to each route loads its lazy chunk.
    expect((await screen.findAllByText(message, {}, { timeout: 5000 })).length).toBeGreaterThan(0)
  })

  it('never shows fabricated figures when data is missing', async () => {
    renderAt('/')
    await screen.findAllByText(/did not respond|Partially unavailable/)
    expect(screen.queryByText('Backups created per day')).not.toBeNull()
    expect(screen.queryByText(/Verification statistics are unavailable/)).not.toBeNull()
  })
})
