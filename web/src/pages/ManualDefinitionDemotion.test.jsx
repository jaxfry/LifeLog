import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import Files from './Files';
import LifeAreas from './LifeAreas';
import { filesAPI, lifeAreasAPI, lifemapAPI } from '../services/api';

vi.mock('../services/api', () => ({
  filesAPI: { listFiles: vi.fn(), uploadFile: vi.fn() },
  lifeAreasAPI: { list: vi.fn(), create: vi.fn(), memories: vi.fn() },
  lifemapAPI: { get: vi.fn() },
}));

function mount(node) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(cleanup);
beforeEach(() => {
  vi.resetAllMocks();
  filesAPI.listFiles.mockResolvedValue([]);
  filesAPI.uploadFile.mockResolvedValue({});
  lifeAreasAPI.list.mockResolvedValue([]);
  lifemapAPI.get.mockResolvedValue({ clusters: [] });
});

describe('manual-definition demotion (REAUDIT-c15)', () => {
  it('Files asks for no category or tags and uploads bare', async () => {
    const user = userEvent.setup();
    const { container } = mount(<Files />);
    expect(await screen.findByText(/Nothing to label/)).toBeTruthy();
    const input = container.querySelector('input[type="file"]');
    await user.upload(input, new File(['hello'], 'letter.pdf', { type: 'application/pdf' }));
    expect(screen.queryByLabelText(/Category/)).toBeNull();
    expect(screen.queryByLabelText(/Tags/)).toBeNull();
    await user.click(screen.getByRole('button', { name: /Upload 1 Files/ }));
    expect(filesAPI.uploadFile).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'letter.pdf' }), {});
  });

  it('Life Areas has no colour picker; a name is enough', async () => {
    const user = userEvent.setup();
    lifeAreasAPI.create.mockResolvedValue({ id: 'a1', name: 'School' });
    const { container } = mount(<LifeAreas />);
    await screen.findByText(/Nothing inferred yet/);
    expect(container.querySelector('input[type="color"]')).toBeNull();
    await user.click(screen.getByText(/Manual areas/));
    await user.type(screen.getByLabelText(/Name only/), 'School');
    await user.click(screen.getByRole('button', { name: 'Add area' }));
    expect(lifeAreasAPI.create).toHaveBeenCalledWith(
      expect.objectContaining({ name: 'School', color: expect.any(String) }));
    expect(lifeAreasAPI.create.mock.calls[0][0]).not.toHaveProperty('description');
  });
});
