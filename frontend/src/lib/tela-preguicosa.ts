import * as React from 'react';
import { matchPath } from 'react-router-dom';

/*
 * `React.lazy` com partida antecipada.
 *
 * Ao abrir o app direto numa tela, o arquivo dela só era pedido depois que a sessão
 * era conferida, e a espera cobrava duas vezes: a do arquivo e a do próprio React, que
 * segura por até 300 ms a troca de um `fallback` recém-mostrado. Os dados da tela só
 * eram buscados depois disso.
 *
 * `precarregar()` busca o arquivo enquanto a sessão é conferida. Com ele em mãos, o
 * `lazy` recebe um "thenable" que responde na hora, e não uma Promise: a Promise, mesmo
 * já resolvida, responde no próximo microtask, e o React mostraria o `fallback`.
 */
type Modulo<P> = { default: React.ComponentType<P> };

export type TelaPreguicosa<P = object> = React.LazyExoticComponent<React.ComponentType<P>> & {
  precarregar: () => Promise<unknown>;
};

export function telaPreguicosa<P = object>(importar: () => Promise<Modulo<P>>): TelaPreguicosa<P> {
  let modulo: Modulo<P> | undefined;
  let emVoo: Promise<Modulo<P>> | undefined;

  const buscar = () => {
    emVoo ??= importar().then(
      (m) => (modulo = m),
      (erro) => {
        emVoo = undefined; // a falha não fica guardada: quem abrir a tela tenta de novo
        throw erro;
      },
    );
    return emVoo;
  };

  const tela = React.lazy(() => {
    const pronto = modulo;
    if (!pronto) return buscar();
    return { then: (ok: (m: Modulo<P>) => void) => ok(pronto) } as unknown as Promise<Modulo<P>>;
  });
  return Object.assign(tela, { precarregar: buscar });
}

/** Começa a buscar as telas do endereço. Se falhar, quem trata é a abertura da tela. */
export function precarregarTelas(
  telas: Record<string, { precarregar: () => Promise<unknown> }[]>,
  caminho: string,
): void {
  for (const [rota, lista] of Object.entries(telas)) {
    if (matchPath(rota, caminho)) lista.forEach((tela) => void tela.precarregar().catch(() => {}));
  }
}
