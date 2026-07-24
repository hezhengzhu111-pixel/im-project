import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:im_l10n/im_l10n.dart';
import 'package:im_ui/im_ui.dart';
import 'package:im_shared_features/auth.dart';
import 'package:im_shared_features/chat.dart' as shared_chat;
import 'package:im_shared_features/contacts.dart' as shared_contacts;
import 'adapters/desktop_network_adapter.dart';
import 'core/logging/app_logger.dart';
import 'core/router/app_router.dart';
import 'core/theme/app_theme.dart';
import 'core/di/platform_providers.dart';
import 'core/settings/settings_persistence.dart';
import 'core/activation/desktop_activation_controller.dart';
import 'core/window/desktop_window_lifecycle.dart';

class App extends ConsumerStatefulWidget {
  final SettingsPersistence settingsPersistence;
  final String appTitle;
  final DesktopActivationController? activationController;
  final DesktopWindowLifecyclePort? windowLifecycle;

  const App({
    super.key,
    required this.settingsPersistence,
    required this.appTitle,
    this.activationController,
    this.windowLifecycle,
  });

  @override
  ConsumerState<App> createState() => _AppState();
}

class _AppState extends ConsumerState<App> with WidgetsBindingObserver {
  ProviderSubscription<String>? _languageSub;
  ProviderSubscription<ThemeMode>? _themeSub;
  ProviderSubscription<AuthState>? _authSub;
  ProviderSubscription<shared_chat.ChatState>? _chatNotificationSub;
  StreamSubscription<String>? _activationSub;
  late final DesktopActivationController _activationController;
  late final bool _ownsActivationController;
  bool _isRealtimeBootstrapping = false;
  var _lifecycleState = AppLifecycleState.resumed;
  final Set<String> _knownIncomingMessageIds = <String>{};

  @override
  void initState() {
    super.initState();
    _ownsActivationController = widget.activationController == null;
    _activationController = widget.activationController ??
        DesktopActivationController(uriScheme: 'im');
    _activationSub = _activationController.routes.listen(_activateRoute);
    WidgetsBinding.instance.addObserver(this);
    // Listen for language changes and persist
    _languageSub = ref.listenManual<String>(languageProvider, (previous, next) {
      widget.settingsPersistence.setLanguage(next);
    });

    // Listen for theme changes and persist
    _themeSub = ref.listenManual<ThemeMode>(themeModeProvider, (previous, next) {
      widget.settingsPersistence.setThemeMode(next);
    });

    // Authentication persistence is owned by AuthNotifier/HTTP. This listener
    // only starts realtime state after a restored or new authenticated session.
    _authSub = ref.listenManual<AuthState>(authStateProvider, (previous, next) {
      if (next.isAuthenticated && previous?.user?.id != next.user?.id) {
        _subscribeToIncomingMessages();
        unawaited(_bootstrapRealtimeState());
        _activatePendingRoute();
      } else if (!next.isAuthenticated && previous?.isAuthenticated == true) {
        _chatNotificationSub?.close();
        _chatNotificationSub = null;
        _knownIncomingMessageIds.clear();
        final lifecycle = widget.windowLifecycle;
        if (lifecycle != null) unawaited(lifecycle.updateUnreadCount(0));
      }
    });

    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final httpClient = ref.read(httpClientProvider);
      if (httpClient is DesktopNetworkService) {
        httpClient.onAuthFailure = () {
          if (!mounted) return;
          unawaited(
            ref.read(authStateProvider.notifier).invalidateSession(),
          );
        };
      }
      unawaited(ref.read(authStateProvider.notifier).checkAuth());
      _activatePendingRoute();
    });
  }

  void _subscribeToIncomingMessages() {
    _chatNotificationSub?.close();
    _knownIncomingMessageIds.clear();
    _chatNotificationSub = ref.listenManual<shared_chat.ChatState>(
      shared_chat.chatStateProvider,
      (previous, next) {
        final lifecycle = widget.windowLifecycle;
        if (lifecycle != null) {
          final unreadCount = next.sessions.fold<int>(
            0,
            (total, session) => total + session.unreadCount,
          );
          unawaited(lifecycle.updateUnreadCount(unreadCount));
        }
        final currentUserId = ref.read(authStateProvider).user?.id;
        for (final entry in next.messages.entries) {
          for (final message in entry.value) {
            if (message.senderId == currentUserId) continue;
            final identity = message.clientMessageId ?? message.id;
            final isNew = _knownIncomingMessageIds.add(identity);
            if (!isNew ||
                previous == null ||
                _lifecycleState == AppLifecycleState.resumed) {
              continue;
            }
            unawaited(
              ref.read(notificationPortProvider).showNotification(
                    title: '新消息',
                    body: '打开客户端查看消息',
                    payload: entry.key,
                  ),
            );
          }
        }
      },
      fireImmediately: true,
    );
  }

  void _activatePendingRoute() {
    final route = _activationController.takePendingRoute();
    if (route != null) _activateRoute(route);
  }

  void _activateRoute(String route) {
    if (!mounted || !ref.read(authStateProvider).isAuthenticated) return;
    ref.read(routerProvider).go(route);
    _activationController.takePendingRoute();
  }

  Future<void> _bootstrapRealtimeState() async {
    if (_isRealtimeBootstrapping) return;
    _isRealtimeBootstrapping = true;
    try {
      await Future.wait([
        ref.read(shared_chat.chatStateProvider.notifier).loadSessions(),
        ref.read(shared_contacts.contactsStateProvider.notifier).loadFriends(),
      ]);
    } catch (error, stackTrace) {
      AppLogger().error(
        'Realtime bootstrap failed',
        error,
        stackTrace,
        'ws',
      );
    } finally {
      _isRealtimeBootstrapping = false;
    }
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _languageSub?.close();
    _themeSub?.close();
    _authSub?.close();
    _chatNotificationSub?.close();
    _activationSub?.cancel();
    if (_ownsActivationController) {
      unawaited(_activationController.dispose());
    }
    final lifecycle = widget.windowLifecycle;
    if (lifecycle != null) unawaited(lifecycle.dispose());
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    _lifecycleState = state;
    if (state != AppLifecycleState.resumed ||
        !ref.read(authStateProvider).isAuthenticated) {
      return;
    }
    unawaited(ref.read(wsClientProvider).reconnect());
  }

  @override
  Widget build(BuildContext context) {
    final router = ref.watch(routerProvider);
    final authState = ref.watch(authStateProvider);
    final locale = ref.watch(languageProvider);
    final themeMode = ref.watch(themeModeProvider);

    return MaterialApp.router(
      title: widget.appTitle,
      theme: AppTheme.lightTheme,
      darkTheme: AppTheme.darkTheme,
      themeMode: themeMode,
      locale: Locale(locale),
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      builder: (context, child) {
        if (!authState.authReady) {
          return const _AuthBootstrapSplash();
        }
        return BreakpointScope(
          child: child ?? const SizedBox.shrink(),
        );
      },
      routerConfig: router,
      debugShowCheckedModeBanner: false,
    );
  }
}

class _AuthBootstrapSplash extends StatelessWidget {
  const _AuthBootstrapSplash();

  @override
  Widget build(BuildContext context) {
    return const Scaffold(
      key: ValueKey('auth-bootstrap-splash'),
      body: Center(child: CircularProgressIndicator()),
    );
  }
}
