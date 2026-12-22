import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { render } from '@/test/utils';
import { apiClient } from '@/api/client';
import { AccountStatementDialog } from '../AccountStatementDialog';

vi.mock('@/api/client', () => ({ apiClient: { get: vi.fn() } }));

const TOTAL = 150;

describe('AccountStatementDialog', () => {
  beforeEach(() => {
    vi.mocked(apiClient.get).mockImplementation(async (_url, config) => {
      const { limit, offset } = config!.params as { limit: number; offset: number };
      const n = Math.min(limit, TOTAL - offset);
      return {
        data: {
          account_id: 1, account_name: 'Itaú', currency: 'BRL', balance: '10.00', total: TOTAL,
          entries: Array.from({ length: n }, (_, i) => ({
            occurred_on: '2026-08-01', source: 'income', title: `Linha ${offset + i}`,
            amount: '1.00', running_balance: '10.00', reference_id: offset + i, workspace_id: null,
          })),
        },
      };
    });
  });

  it('busca o extrato em páginas e acrescenta a seguinte', async () => {
    render(<AccountStatementDialog accountId={1} accountName="Itaú" onClose={vi.fn()} />);
    expect(await screen.findByText('Linha 0')).toBeInTheDocument();
    expect(screen.queryByText('Linha 100')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Mostrar mais (50 restantes)' }));
    expect(await screen.findByText('Linha 149')).toBeInTheDocument();
    expect(screen.getByText('Linha 0')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: /Mostrar mais/ })).not.toBeInTheDocument(),
    );
  });
});
