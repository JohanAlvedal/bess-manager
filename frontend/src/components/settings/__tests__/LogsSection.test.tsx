import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { LogsSection } from '../LogsSection';
import * as scheduleApi from '../../../api/scheduleApi';

const LOG = [
  '2026-12-02 06:00:00 | INFO  | scheduler - Optimization complete',
  '2026-12-02 06:00:01 | WARNING | ha_api - Sensor slow to respond',
  '2026-12-02 06:00:02 | ERROR | inverter - Write failed',
  'Traceback (most recent call last):',
  '2026-12-02 06:00:03 | INFO  | scheduler - Next run in 15 min',
].join('\n');

describe('LogsSection', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('does not fetch the log until the card is opened', () => {
    const spy = vi.spyOn(scheduleApi, 'fetchLogTail').mockResolvedValue(LOG);

    render(<LogsSection />);

    expect(spy).not.toHaveBeenCalled();
  });

  it('shows only errors, with their traceback, under the Errors filter', async () => {
    vi.spyOn(scheduleApi, 'fetchLogTail').mockResolvedValue(LOG);
    render(<LogsSection />);

    fireEvent.click(screen.getByRole('button', { name: /logs/i }));
    await waitFor(() => expect(screen.getByText(/Optimization complete/)).toBeInTheDocument());

    fireEvent.click(screen.getByRole('tab', { name: 'Errors' }));

    expect(screen.getByText(/Write failed/)).toBeInTheDocument();
    expect(screen.getByText(/Traceback/)).toBeInTheDocument();
    expect(screen.queryByText(/Sensor slow to respond/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Optimization complete/)).not.toBeInTheDocument();
  });

  it('filters lines by search text', async () => {
    vi.spyOn(scheduleApi, 'fetchLogTail').mockResolvedValue(LOG);
    render(<LogsSection />);

    fireEvent.click(screen.getByRole('button', { name: /logs/i }));
    await waitFor(() => expect(screen.getByText(/Optimization complete/)).toBeInTheDocument());

    fireEvent.change(screen.getByPlaceholderText('Search'), { target: { value: 'sensor' } });

    expect(screen.getByText(/Sensor slow to respond/)).toBeInTheDocument();
    expect(screen.queryByText(/Optimization complete/)).not.toBeInTheDocument();
  });

  it('shows an error instead of an empty log when the fetch fails', async () => {
    vi.spyOn(scheduleApi, 'fetchLogTail').mockRejectedValue(new Error('Log file not found'));
    render(<LogsSection />);

    fireEvent.click(screen.getByRole('button', { name: /logs/i }));

    await waitFor(() => expect(screen.getByText(/Could not load log: Log file not found/)).toBeInTheDocument());
  });
});
