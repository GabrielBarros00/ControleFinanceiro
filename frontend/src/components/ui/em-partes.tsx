import * as React from 'react';
import { Button } from '@/components/ui/button';

/**
 * Desenha uma lista longa aos poucos: os primeiros `passo` itens e um botão que
 * traz mais. Centenas de linhas montadas de uma vez travavam a tela no celular.
 * O total e as somas são de quem chama, sobre a lista INTEIRA.
 */
export function EmPartes<T>({
  itens,
  passo = 50,
  children,
}: {
  itens: T[];
  passo?: number;
  children: (visiveis: T[]) => React.ReactNode;
}) {
  const [limite, setLimite] = React.useState(passo);
  return (
    <>
      {children(itens.slice(0, limite))}
      {itens.length > limite && (
        <MostrarMais restantes={itens.length - limite} onClick={() => setLimite((n) => n + passo)} />
      )}
    </>
  );
}

export function MostrarMais({
  restantes,
  onClick,
  pending,
}: {
  restantes: number;
  onClick: () => void;
  pending?: boolean;
}) {
  return (
    <div className="flex justify-center p-3">
      <Button variant="outline" size="sm" onClick={onClick} pending={pending}>
        Mostrar mais ({restantes} {restantes === 1 ? 'restante' : 'restantes'})
      </Button>
    </div>
  );
}
