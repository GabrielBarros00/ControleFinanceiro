import * as React from 'react';
import { render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { precarregarTelas, telaPreguicosa } from '../tela-preguicosa';

const Tela = () => <p>tela</p>;

function abrir(Componente: React.ComponentType) {
  return render(
    <React.Suspense fallback={<p>carregando</p>}>
      <Componente />
    </React.Suspense>,
  );
}

test('precarregada, abre de primeira, sem passar pelo carregando', async () => {
  const importar = vi.fn(async () => ({ default: Tela }));
  const Preguicosa = telaPreguicosa(importar);
  await Preguicosa.precarregar();

  abrir(Preguicosa);

  expect(screen.getByText('tela')).toBeInTheDocument();
  expect(screen.queryByText('carregando')).not.toBeInTheDocument();
  expect(importar).toHaveBeenCalledTimes(1);
});

test('sem precarga, continua funcionando como o React.lazy', async () => {
  abrir(telaPreguicosa(async () => ({ default: Tela })));

  expect(screen.getByText('carregando')).toBeInTheDocument();
  expect(await screen.findByText('tela')).toBeInTheDocument();
});

test('precarga que falha não impede a tela de abrir depois', async () => {
  const importar = vi
    .fn<() => Promise<{ default: React.ComponentType }>>()
    .mockRejectedValueOnce(new Error('sem rede'))
    .mockResolvedValue({ default: Tela });
  const Preguicosa = telaPreguicosa(importar);
  precarregarTelas({ '/a': [Preguicosa] }, '/a');
  await vi.waitFor(() => expect(importar).toHaveBeenCalledTimes(1));
  await Promise.resolve();

  abrir(Preguicosa);

  expect(await screen.findByText('tela')).toBeInTheDocument();
  expect(importar).toHaveBeenCalledTimes(2);
});

test('só busca as telas do endereço aberto', () => {
  const tela = () => ({ precarregar: vi.fn(async () => undefined) });
  const [inicio, dividas] = [tela(), tela()];

  precarregarTelas({ '/w/:workspaceId': [inicio], '/w/:workspaceId/debts': [dividas] }, '/w/7/debts');

  expect(dividas.precarregar).toHaveBeenCalledTimes(1);
  expect(inicio.precarregar).not.toHaveBeenCalled();
});
