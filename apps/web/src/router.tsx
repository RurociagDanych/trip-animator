import {
  Outlet,
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
  type RouterHistory,
} from "@tanstack/react-router";
import { RouteLoadingFallback } from "./components/layout/RouteLoadingFallback";
import { ForgotPasswordPage } from "./routes/ForgotPasswordPage";
import { GoogleCallbackPage } from "./routes/GoogleCallbackPage";
import { NotFoundPage } from "./routes/NotFoundPage";
import { PrivacyPage } from "./routes/PrivacyPage";
import { ResetPasswordPage } from "./routes/ResetPasswordPage";
import { StravaCallbackPage } from "./routes/StravaCallbackPage";
import { TermsPage } from "./routes/TermsPage";
import { VerifyEmailPage } from "./routes/VerifyEmailPage";

const LazyDashboardPage = lazyRouteComponent(
  () => import("./routes/DashboardPage"),
  "DashboardPage",
);
const LazyLoginPage = lazyRouteComponent(
  () => import("./routes/LoginPage"),
  "LoginPage",
);
const LazyAccountPage = lazyRouteComponent(
  () => import("./routes/AccountPage"),
  "AccountPage",
);
const LazyEditorPage = lazyRouteComponent(
  () => import("./routes/EditorPage"),
  "EditorPage",
);
const LazyRenderHarnessPage = lazyRouteComponent(
  () => import("./routes/RenderHarnessPage"),
  "RenderHarnessPage",
);
const LazyShareViewPage = lazyRouteComponent(
  () => import("./routes/ShareViewPage"),
  "ShareViewPage",
);

const rootRoute = createRootRoute({
  component: Outlet,
});

const dashboardRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/",
  component: LazyDashboardPage,
  pendingComponent: RouteLoadingFallback,
});

const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/login",
  component: LazyLoginPage,
  pendingComponent: RouteLoadingFallback,
});

const stravaCallbackRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/strava/callback",
  component: StravaCallbackPage,
});

const googleCallbackRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/auth/google/callback",
  component: GoogleCallbackPage,
});

const verifyEmailRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/verify-email",
  component: VerifyEmailPage,
});

const forgotPasswordRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/forgot-password",
  component: ForgotPasswordPage,
});

const resetPasswordRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/reset-password",
  component: ResetPasswordPage,
});

const accountRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/account",
  component: LazyAccountPage,
  pendingComponent: RouteLoadingFallback,
});

const editorRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/projects/$projectId",
  component: LazyEditorPage,
  pendingComponent: RouteLoadingFallback,
});

const renderHarnessRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/render/$jobId",
  component: LazyRenderHarnessPage,
});

const shareViewRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/share/$slug",
  component: LazyShareViewPage,
  pendingComponent: RouteLoadingFallback,
});

const privacyRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/privacy",
  component: PrivacyPage,
});

const termsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/terms",
  component: TermsPage,
});

const routeTree = rootRoute.addChildren([
  dashboardRoute,
  loginRoute,
  stravaCallbackRoute,
  googleCallbackRoute,
  verifyEmailRoute,
  forgotPasswordRoute,
  resetPasswordRoute,
  accountRoute,
  editorRoute,
  renderHarnessRoute,
  shareViewRoute,
  privacyRoute,
  termsRoute,
]);

export function createAppRouter(history?: RouterHistory) {
  return createRouter({
    routeTree,
    history,
    defaultPreload: "intent",
    defaultNotFoundComponent: NotFoundPage,
  });
}

export const appRouter = createAppRouter();

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof appRouter;
  }
}
