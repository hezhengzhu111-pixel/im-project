import 'dart:async';

class DesktopActivationController {
  DesktopActivationController({
    required this.uriScheme,
    this.onWindowActivate,
  });

  final String uriScheme;
  final FutureOr<void> Function()? onWindowActivate;
  final _routes = StreamController<String>.broadcast();
  String? _pendingRoute;

  Stream<String> get routes => _routes.stream;

  void handleArguments(List<String> arguments) {
    for (final argument in arguments) {
      final route = routeForPayload(argument);
      if (route != null) {
        activate(route);
        return;
      }
    }
  }

  void handleNotificationPayload(String? payload) {
    final route = routeForPayload(payload);
    if (route != null) activate(route);
  }

  void activate(String route) {
    final activation = onWindowActivate?.call();
    if (activation is Future<void>) unawaited(activation);
    _pendingRoute = route;
    _routes.add(route);
  }

  String? takePendingRoute() {
    final route = _pendingRoute;
    _pendingRoute = null;
    return route;
  }

  String? routeForPayload(String? payload) {
    final value = payload?.trim();
    if (value == null || value.isEmpty || value.length > 512) return null;

    if (value.startsWith('/chat/')) {
      return _chatRoute(value.substring('/chat/'.length));
    }

    final uri = Uri.tryParse(value);
    if (uri != null && uri.scheme.toLowerCase() == uriScheme) {
      if (uri.host == 'chat' && uri.pathSegments.isNotEmpty) {
        return _chatRoute(uri.pathSegments.first);
      }
      if (uri.pathSegments.length >= 2 && uri.pathSegments.first == 'chat') {
        return _chatRoute(uri.pathSegments[1]);
      }
    }

    if (!value.startsWith('-') &&
        !value.contains('/') &&
        !value.contains(':')) {
      return _chatRoute(value);
    }
    return null;
  }

  String? _chatRoute(String encodedSessionId) {
    final sessionId = Uri.decodeComponent(encodedSessionId).trim();
    if (sessionId.isEmpty ||
        sessionId.length > 256 ||
        sessionId.contains(RegExp(r'[\x00-\x1f]'))) {
      return null;
    }
    return '/chat/${Uri.encodeComponent(sessionId)}';
  }

  Future<void> dispose() => _routes.close();
}
