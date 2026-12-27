import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

afterEach(cleanup);

const mockSourcesList = vi.fn();
const mockSourcesCreate = vi.fn();
const mockGetExtensions = vi.fn();
const mockLifeAreasList = vi.fn();

vi.mock('../services/api', () => ({
  sourcesAPI: {
    list: (...args) => mockSourcesList(...args),
    create: (...args) => mockSourcesCreate(...args),
    sync: vi.fn(),
    update: vi.fn(),
    disconnect: vi.fn(),
  },
  extensionsAPI: {
    getExtensions: (...args) => mockGetExtensions(...args),
  },
  lifeAreasAPI: {
    list: (...args) => mockLifeAreasList(...args),
  },
}));

import Sources from './Sources';

function renderSources() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Sources />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('Sources page', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSourcesList.mockResolvedValue([]);
    mockLifeAreasList.mockResolvedValue([{ id: 'area-1', name: 'School' }]);
    mockGetExtensions.mockResolvedValue([
      {
        id: 'com.lifelog.canvas',
        is_active: true,
        config: {
          name: 'Canvas',
          capabilities: ['collector', 'normalizer'],
          collection_mode: 'server_poll',
        },
      },
      {
        id: 'com.lifelog.ics',
        is_active: true,
        config: {
          name: 'Calendar Feed (ICS)',
          capabilities: ['collector', 'normalizer'],
          collection_mode: 'server_poll',
        },
      },
      {
        id: 'com.lifelog.aw',
        is_active: true,
        config: {
          name: 'ActivityWatch',
          capabilities: ['client_collector', 'normalizer'],
          collection_mode: 'client_push',
          client: { file: 'collector.py', type: 'python' },
        },
      },
      {
        id: 'com.lifelog.ios',
        is_active: true,
        config: {
          name: 'iPhone (iOS)',
          capabilities: ['client_collector', 'normalizer'],
          collection_mode: 'client_push',
        },
      },
    ]);
  });

  it('shows only server-polled connectors in the Add a source dropdown and lists device collectors separately', async () => {
    renderSources();

    const select = await screen.findByLabelText('Source type');
    const optionValues = Array.from(select.querySelectorAll('option')).map((opt) => opt.value);
    expect(optionValues).toContain('com.lifelog.canvas');
    expect(optionValues).toContain('com.lifelog.ics');
    expect(optionValues).not.toContain('com.lifelog.aw');
    expect(optionValues).not.toContain('com.lifelog.ios');

    expect(screen.getByText('Device collectors')).toBeTruthy();
    expect(screen.getByText('ActivityWatch')).toBeTruthy();
    expect(screen.getByText('iPhone (iOS)')).toBeTruthy();
  });

  it('submits private ICS feed_url in secrets rather than public config', async () => {
    const user = userEvent.setup();
    mockSourcesCreate.mockResolvedValue({ id: 'conn-1' });
    renderSources();

    const select = await screen.findByLabelText('Source type');
    await user.selectOptions(select, 'com.lifelog.ics');
    await user.type(screen.getByPlaceholderText('Connection name'), 'Personal Calendar');
    await user.type(
      screen.getByPlaceholderText(/Private iCalendar feed URL/i),
      'https://calendar.example/private/secret-token/basic.ics'
    );
    await user.click(screen.getByRole('button', { name: 'Connect source' }));

    await waitFor(() => expect(mockSourcesCreate).toHaveBeenCalledTimes(1));
    const payload = mockSourcesCreate.mock.calls[0][0];
    expect(payload.extension_id).toBe('com.lifelog.ics');
    expect(payload.secrets).toEqual({
      feed_url: 'https://calendar.example/private/secret-token/basic.ics',
    });
    expect(payload.config.feed_url).toBeUndefined();
  });
});
