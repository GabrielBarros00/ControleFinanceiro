import * as React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BrowserRouter, Routes, Route, Navigate, useLocation, Link } from 'react-router-dom';
import { OverviewPage } from './pages/OverviewPage';
import { WorkspaceGuard } from './components/layout/WorkspaceGuard';
import { useLastWorkspaceId } from './hooks/use-workspace-id';
import { registerQueryClient } from './api/client';
import { Layout } from './components/layout/Layout';
import { PageHeader } from './components/layout/PageHeader';
import { useAuth } from './hooks/use-auth';
import { useIsPlatformAdmin } from './hooks/use-admin';
import { useTheme } from './hooks/use-theme';
import { Toaster } from './components/ui/toaster';
import { ConfirmProvider } from './components/ui/confirm';
import { ErrorState } from './components/ui/error-state';
import { ErrorBoundary } from './components/layout/ErrorBoundary';
import { Button } from './components/ui/button';
import { precarregarTelas, telaPreguicosa } from './lib/tela-preguicosa';

// Code-splitting por rota: o dashboard carrega no bundle inicial; o resto
// (em especial o recharts dos relatórios) só quando a rota é visitada
const CreditCardList = telaPreguicosa(() => import('./components/credit-cards/CreditCardList').then(m => ({ default: m.CreditCardList })));
const StatementView = telaPreguicosa(() => import('./components/credit-cards/StatementView').then(m => ({ default: m.StatementView })));
const AmortizationTable = telaPreguicosa(() => import('./components/financing/AmortizationTable').then(m => ({ default: m.AmortizationTable })));
const ReportsPage = telaPreguicosa(() => import('./pages/Reports/ReportsPage').then(m => ({ default: m.ReportsPage })));
const SettingsPage = telaPreguicosa(() => import('./pages/Settings/SettingsPage').then(m => ({ default: m.SettingsPage })));
const MyReportsPage = telaPreguicosa(() => import('./pages/MyReportsPage').then(m => ({ default: m.MyReportsPage })));
const GlobalLedgerPage = telaPreguicosa(() => import('./pages/GlobalLedgerPage').then(m => ({ default: m.GlobalLedgerPage })));
const MySettlementsPage = telaPreguicosa(() => import('./pages/MySettlementsPage').then(m => ({ default: m.MySettlementsPage })));
const PersonalSettingsPage = telaPreguicosa(() => import('./pages/Settings/SettingsPage').then(m => ({ default: m.PersonalSettingsPage })));
const RecurringTransactionsPage = telaPreguicosa(() => import('./pages/RecurringTransactionsPage').then(m => ({ default: m.RecurringTransactionsPage })));
const DebtsPage = telaPreguicosa(() => import('./pages/DebtsPage').then(m => ({ default: m.DebtsPage })));
const TransactionsPage = telaPreguicosa(() => import('./pages/TransactionsPage').then(m => ({ default: m.TransactionsPage })));
const ImportPage = telaPreguicosa(() => import('./pages/ImportPage').then(m => ({ default: m.ImportPage })));
const IncomePage = telaPreguicosa(() => import('./pages/IncomePage').then(m => ({ default: m.IncomePage })));
const LoginPage = telaPreguicosa(() => import('./pages/Auth/LoginPage').then(m => ({ default: m.LoginPage })));
const RegisterPage = telaPreguicosa(() => import('./pages/Auth/RegisterPage').then(m => ({ default: m.RegisterPage })));
const ForgotPasswordPage = telaPreguicosa(() => import('./pages/Auth/ForgotPasswordPage').then(m => ({ default: m.ForgotPasswordPage })));
const ResetPasswordPage = telaPreguicosa(() => import('./pages/Auth/ResetPasswordPage').then(m => ({ default: m.ResetPasswordPage })));
const OAuthConsentPage = telaPreguicosa(() => import('./pages/OAuthConsentPage').then(m => ({ default: m.OAuthConsentPage })));
const InviteAcceptPage = telaPreguicosa(() => import('./pages/InviteAcceptPage').then(m => ({ default: m.InviteAcceptPage })));
const WorkspaceHome = telaPreguicosa(() => import('./pages/Home').then(m => ({ default: m.Home })));
const CommitmentsPage = telaPreguicosa(() => import('./pages/CommitmentsPage').then(m => ({ default: m.CommitmentsPage })));
const PayablesPage = telaPreguicosa(() => import('./pages/PayablesPage').then(m => ({ default: m.PayablesPage })));
const AccountsPage = telaPreguicosa(() => import('./pages/AccountsPage'));
const WorkspacePayablesPage = telaPreguicosa(() => import('./pages/WorkspacePayablesPage').then(m => ({ default: m.WorkspacePayablesPage })));
// Área administrativa: lazy como as demais. É a rota que menos gente visita —
// não faz sentido pagar o custo dela no bundle inicial de todo mundo.
const AdminPage = telaPreguicosa(() => import('./pages/Admin/AdminPage').then(m => ({ default: m.AdminPage })));

// O arquivo da tela aberta começa a baixar já, junto com a conferência da sessão, e não
// depois dela. Endereço fora desta lista funciona igual, só sem a partida antecipada.
precarregarTelas(
  {
    '/login': [LoginPage],
    '/me/accounts': [AccountsPage],
    '/me/payables': [PayablesPage],
    '/me/income': [IncomePage],
    '/me/cards': [CreditCardList, StatementView],
    '/me/financing': [AmortizationTable],
    '/me/reports': [MyReportsPage],
    '/me/ledger': [GlobalLedgerPage],
    '/me/commitments': [CommitmentsPage],
    '/me/settlements': [MySettlementsPage],
    '/me/settings': [PersonalSettingsPage],
    '/invite/:token': [InviteAcceptPage],
    '/w/:workspaceId': [WorkspaceHome],
    '/w/:workspaceId/transactions': [TransactionsPage],
    '/w/:workspaceId/payables': [WorkspacePayablesPage],
    '/w/:workspaceId/reports': [ReportsPage],
    '/w/:workspaceId/settings': [SettingsPage],
    '/w/:workspaceId/recurring': [RecurringTransactionsPage],
    '/w/:workspaceId/debts': [DebtsPage],
    '/w/:workspaceId/import': [ImportPage],
  },
  window.location.pathname,
);

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      // Sem defaults, `staleTime: 0` fazia toda invalidação do WebSocket
      // disparar refetch imediato de TODAS as famílias afetadas — e a tabela de
      // ws-events chega a 12 famílias por evento de transação. 30s absorvem a
      // rajada sem deixar dado velho na tela (o WS continua invalidando).
      staleTime: 30_000,
      // 4xx não melhora com repetição: só vale insistir em falha de rede/5xx.
      retry: (failureCount, error) => {
        const status = (error as { response?: { status?: number } })?.response?.status;
        if (status && status >= 400 && status < 500) return false;
        return failureCount < 2;
      },
    },
  },
});

// O interceptor de 401 precisa descartar o cache quando a sessão morre
registerQueryClient(queryClient);

/*
 * Carregamento com saída.
 *
 * O relato que trouxe isto: "volto depois de um tempo e a tela fica preta, como
 * se tentasse carregar, mas não mostra nada — só com F5". A tela era esta: o
 * spinner sobre o fundo escuro, sem prazo e sem nenhum botão. As requisições
 * agora têm prazo (`api/client.ts`) e a carga tenta de novo sozinha; mas, se a
 * espera passar do razoável, a tela precisa DIZER isso e oferecer o que a pessoa
 * fazia por conta própria. No app instalado não há botão de recarregar à vista.
 */
const DEMORA_MS = 8_000;

function AvisoDeDemora() {
  const [demorou, setDemorou] = React.useState(false);
  React.useEffect(() => {
    const id = setTimeout(() => setDemorou(true), DEMORA_MS);
    return () => clearTimeout(id);
  }, []);
  if (!demorou) return null;
  return (
    <div role="status" className="flex max-w-xs flex-col items-center gap-3 text-center">
      <p className="text-sm text-muted-foreground">
        Está demorando mais que o normal. A conexão pode ter caído enquanto o app estava parado.
      </p>
      <Button variant="outline" size="sm" onClick={() => window.location.reload()}>
        Recarregar
      </Button>
    </div>
  );
}

function RouteFallback() {
  return (
    <div className="min-h-[50vh] flex flex-col items-center justify-center gap-6 p-6">
      <div className="h-10 w-10 border-4 border-primary/20 border-t-primary rounded-full animate-spin" />
      <AvisoDeDemora />
    </div>
  );
}

interface ProtectedRouteProps {
  children: React.ReactNode;
}

/**
 * Guarda de rota autenticada.
 *
 * O estado vem do `useAuth()` (react-query) e NÃO do espelho em Zustand. A
 * diferença é a corrida que deixava o cadastro intermitente no E2E: depois do
 * auto-login, `invalidateQueries(['auth-me'])` marca a query como suja e dispara
 * um refetch — mas o store só é atualizado quando esse refetch RESOLVE. Entre
 * uma coisa e outra ele fica em `isLoading: false` + `isAuthenticated: false`,
 * um estado que significa "sessão morta" e mandava direto para `/login`,
 * enquanto a requisição de sessão ainda estava em voo e voltaria 200.
 *
 * `isFetching` fecha a janela: enquanto há requisição de sessão pendente, o
 * guard espera em vez de concluir que não há sessão.
 */
const ProtectedRoute = ({ children }: ProtectedRouteProps) => {
  const { isAuthenticated, isLoading, falhaDeConexao, tentarSessaoDeNovo } = useAuth();
  const location = useLocation();

  /*
   * "Não consegui perguntar" vem ANTES de "você não está logado".
   *
   * Com a API inalcançável, `auth-me` falha e `isAuthenticated` fica falso — e
   * o app mandava para `/login` quem tinha sessão válida, com um "Bem-vindo,
   * entre com suas credenciais" que dá a entender que a conta se perdeu. A
   * senha digitada em seguida também falha, agora com erro de credencial, que é
   * a pista errada.
   */
  if (falhaDeConexao) {
    return (
      <div className="min-h-dvh flex items-center justify-center bg-background p-6">
        <ErrorState
          className="max-w-md"
          title="Sem conexão com o servidor"
          message="Não foi possível falar com o servidor. Sua sessão continua válida — assim que a conexão voltar, é só tentar de novo."
          onRetry={tentarSessaoDeNovo}
        />
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className="min-h-dvh flex items-center justify-center bg-background p-6">
        <div className="flex flex-col items-center gap-4">
          <div className="h-12 w-12 border-4 border-primary/20 border-t-primary rounded-full animate-spin" />
          <p className="text-muted-foreground text-sm font-medium animate-pulse">Carregando sua sessão...</p>
          <AvisoDeDemora />
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    // Guarda a rota original COMPLETA (ex: /transactions?month=2026-05) para
    // voltar após o login. Só o pathname perdia a query string e o hash.
    const from = `${location.pathname}${location.search}${location.hash}`;
    return <Navigate to="/login" replace state={{ from }} />;
  }
  return <>{children}</>;
};

/**
 * Guarda da área administrativa (ADR 0026).
 *
 * Conveniência de interface, não segurança: quem barra de verdade é
 * `require_platform_role` no servidor, e as rotas de `/admin` respondem 404 para
 * quem não tem papel. Isto evita que um usuário comum que digite `/admin` veja
 * uma tela quebrada de requisições falhando — manda de volta para a visão geral.
 */
const AdminRoute = ({ children }: ProtectedRouteProps) => {
  const ehAdmin = useIsPlatformAdmin();
  if (!ehAdmin) return <Navigate to="/overview" replace />;
  return <>{children}</>;
};

function CardsPage() {
  // Cartão é PESSOAL (ADR 0021): não é mais zerado ao trocar de workspace,
  // porque não pertence a nenhum.
  const [selectedCardId, setSelectedCardId] = React.useState<number | null>(null);

  return (
    <div className="space-y-12">
      <PageHeader
        title="Cartões"
        subtitle="Seus cartões e faturas. Só você os vê — em qualquer espaço."
      />
      <CreditCardList selectedCardId={selectedCardId} onSelectCard={setSelectedCardId} />
      <div className="space-y-6">
        <h2 className="text-xl font-semibold text-foreground">Faturas do cartão</h2>
        <StatementView cardId={selectedCardId} />
      </div>
    </div>
  );
}

/**
 * Rotas ANTIGAS (`/transactions`, `/income`, …) caem no último workspace
 * visitado; sem nenhum, na visão global. É o que mantém link velho e favorito
 * funcionando depois de o workspace ter ido para a URL (ADR 0020).
 */
function RedirectParaWorkspace({ sub = '' }: { sub?: string }) {
  const ultimo = useLastWorkspaceId();
  return <Navigate to={ultimo ? `/w/${ultimo}${sub}` : '/overview'} replace />;
}

/**
 * 404 — e ela existe por uma razão de UX, não de completude.
 *
 * Qualquer endereço desconhecido caía em `/overview` **em silêncio**. Quem
 * clicava num link antigo, num favorito de um espaço do qual saiu, ou num link
 * compartilhado por engano, aterrissava no "Seu mês" sem nenhuma explicação — e
 * a dúvida que fica ("o endereço estava errado ou eu perdi o acesso?") pede
 * ações opostas.
 */
function PaginaNaoEncontrada() {
  const location = useLocation();
  return (
    <div className="min-h-dvh flex flex-col items-center justify-center gap-6 bg-background p-6 text-center">
      <div className="space-y-2">
        <p className="text-sm font-semibold text-muted-foreground">Página não encontrada</p>
        <h1 className="text-2xl font-semibold text-foreground">
          Não existe nada em <span className="font-mono text-xl">{location.pathname}</span>
        </h1>
        <p className="mx-auto max-w-md text-sm text-muted-foreground">
          O endereço pode ter mudado, ou o link que você seguiu está desatualizado.
        </p>
      </div>
      <Link
        to="/overview"
        className="rounded-lg bg-primary px-5 py-2.5 text-sm font-medium text-primary-foreground transition-colors hover:bg-primary/90"
      >
        Ir para o início
      </Link>
    </div>
  );
}

/**
 * Tela de erro em volta das rotas, e não só na raiz: aqui dentro ela conhece o
 * caminho, e mudar de caminho (o "voltar" do celular) a limpa sem recarregar.
 */
function LimiteDasRotas({ children }: { children: React.ReactNode }) {
  const { pathname } = useLocation();
  return <ErrorBoundary resetKey={pathname}>{children}</ErrorBoundary>;
}

function AppContent() {
  // Initialize auth and theme
  useAuth();
  useTheme();

  return (
    <BrowserRouter>
      <div className="min-h-dvh bg-background text-foreground font-sans selection:bg-primary/30">
        <ConfirmProvider>
        <LimiteDasRotas>
        <React.Suspense fallback={<RouteFallback />}>
        <Routes>
          {/* Public Routes */}
          <Route path="/login" element={<LoginPage />} />
          <Route path="/register" element={<RegisterPage />} />
          <Route path="/forgot-password" element={<ForgotPasswordPage />} />
          <Route path="/reset-password" element={<ResetPasswordPage />} />
          
          {/* ---- PESSOAL: sem workspace no caminho (ADR 0020 + 0021) ----
              Renda, cartões, contas e financiamentos vieram para cá na Onda 5:
              são da PESSOA e a acompanham em todos os workspaces. */}
          <Route path="/overview" element={
            <ProtectedRoute><Layout><OverviewPage /></Layout></ProtectedRoute>
          } />
          {/* Contas a pagar (ADR 0029): o que ainda não saiu do caixa. Eixo
              diferente de `/me/commitments`, que é fatura e financiamento — a
              instituição, não a conta do mês. */}
          <Route path="/me/accounts" element={
            <ProtectedRoute><Layout><AccountsPage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/payables" element={
            <ProtectedRoute><Layout><PayablesPage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/income" element={
            <ProtectedRoute><Layout><IncomePage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/cards" element={
            <ProtectedRoute><Layout><CardsPage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/financing" element={
            <ProtectedRoute>
              <Layout title="Financiamentos" subtitle="Seus contratos e o cronograma de amortização.">
                <AmortizationTable />
              </Layout>
            </ProtectedRoute>
          } />
          <Route path="/me/reports" element={
            <ProtectedRoute><Layout><MyReportsPage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/ledger" element={
            <ProtectedRoute><Layout><GlobalLedgerPage /></Layout></ProtectedRoute>
          } />
          <Route path="/me/commitments" element={
            <ProtectedRoute>
              <Layout title="Compromissos financeiros" subtitle="Faturas e financiamentos a vencer — seus, em todos os seus espaços.">
                <CommitmentsPage />
              </Layout>
            </ProtectedRoute>
          } />
          {/* Acertos entre pessoas somando as casas (ADR 0027). `/w/:id/debts`
              continua existindo e é outra pergunta: "como está ESTE espaço",
              inclusive as dívidas entre terceiros, que aqui não aparecem. */}
          <Route path="/me/settlements" element={
            <ProtectedRoute><Layout><MySettlementsPage /></Layout></ProtectedRoute>
          } />
          {/* Perfil, senha, contas e tema não pertencem a workspace nenhum e
              mesmo assim só existiam dentro de `/w/:id/settings` — quem ficasse
              sem workspace válido não alcançava a própria senha pela interface. */}
          <Route path="/me/settings" element={
            <ProtectedRoute><Layout><PersonalSettingsPage /></Layout></ProtectedRoute>
          } />

          {/* Consentimento de agente de IA (ADR 0035): fora do Layout, como o
              login — é uma decisão isolada, e o menu do app ao lado só
              distrairia de "quem está pedindo acesso a quê". */}
          <Route path="/oauth/consent" element={
            <ProtectedRoute><OAuthConsentPage /></ProtectedRoute>
          } />
          <Route path="/invite/:token" element={
            <ProtectedRoute><InviteAcceptPage /></ProtectedRoute>
          } />

          {/* ---- PLATAFORMA: quem opera o site (ADR 0026) ----
              Terceiro eixo, ao lado do pessoal e do workspace. Não leva
              `workspace_id` no caminho porque nada aqui pertence a uma casa —
              e nada aqui alcança o dinheiro de ninguém. */}
          <Route path="/admin" element={
            <ProtectedRoute>
              <AdminRoute>
                <Layout
                  title="Administração"
                  subtitle="Pessoas, convites e configuração do site."
                >
                  <AdminPage />
                </Layout>
              </AdminRoute>
            </ProtectedRoute>
          } />

          {/* ---- WORKSPACE: o id vive na URL ---- */}
          <Route path="/w/:workspaceId" element={
            <ProtectedRoute><Layout><WorkspaceGuard /></Layout></ProtectedRoute>
          }>
            <Route index element={<WorkspaceHome />} />
            <Route path="transactions" element={<TransactionsPage />} />
            <Route path="payables" element={<WorkspacePayablesPage />} />
            <Route path="reports" element={<ReportsPage />} />
            <Route path="settings" element={<SettingsPage />} />
            <Route path="recurring" element={<RecurringTransactionsPage />} />
            <Route path="debts" element={<DebtsPage />} />
            <Route path="import" element={<ImportPage />} />
          </Route>

          {/* ---- Rotas antigas ----
              As que viraram PESSOAIS vão direto para `/me/...`; as que continuam
              sendo do workspace caem na última casa aberta. `/` é o Início
              GLOBAL (ADR 0020), não o painel de um workspace. */}
          <Route path="/" element={<Navigate to="/overview" replace />} />
          {Object.entries({
            income: '/me/income',
            cards: '/me/cards',
            financing: '/me/financing',
            liabilities: '/me/commitments',
          }).map(([antiga, nova]) => (
            <Route key={antiga} path={`/${antiga}`} element={<Navigate to={nova} replace />} />
          ))}
          {/* Também com o prefixo de workspace: quem tinha `/w/1/cards` salvo */}
          {Object.entries({
            'w/:workspaceId/income': '/me/income',
            'w/:workspaceId/cards': '/me/cards',
            'w/:workspaceId/financing': '/me/financing',
            'w/:workspaceId/liabilities': '/me/commitments',
          }).map(([antiga, nova]) => (
            <Route key={antiga} path={`/${antiga}`} element={<Navigate to={nova} replace />} />
          ))}
          {['transactions', 'payables', 'reports', 'settings', 'recurring', 'debts', 'import'].map((rota) => (
            <Route
              key={rota}
              path={`/${rota}`}
              element={<ProtectedRoute><RedirectParaWorkspace sub={`/${rota}`} /></ProtectedRoute>}
            />
          ))}

          {/* Página que NÃO existe: dizer isso, em vez de fingir que a pessoa
              pediu o Início. Um redirecionamento silencioso deixa quem clicou
              num link velho sem saber se errou o endereço ou se perdeu acesso a
              alguma coisa — e as duas situações pedem reações diferentes. */}
          <Route path="*" element={<PaginaNaoEncontrada />} />
        </Routes>
        </React.Suspense>
        </LimiteDasRotas>
        </ConfirmProvider>
        <Toaster />
      </div>
    </BrowserRouter>
  );
}

function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <AppContent />
    </QueryClientProvider>
  );
}

export default App;
