import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:im_core/core.dart';
import '../core/logging/app_logger.dart';

typedef WsTicketProvider = Future<String?> Function();

/// Desktop WebSocket client adapter using dart:io.
///
/// Provides a real WebSocket connection for desktop platforms with
/// automatic reconnection, message streaming, and connection state management.
class DesktopWsAdapter implements WsClientPort {
  DesktopWsAdapter({
    required this.ticketUrl,
    required String wsBaseUrl,
    WsTicketProvider? ticketProvider,
  })  : _wsBaseUrl = wsBaseUrl,
        _ticketProvider = ticketProvider;

  final String ticketUrl;
  final String _wsBaseUrl;
  final WsTicketProvider? _ticketProvider;

  WebSocket? _socket;
  StreamSubscription<dynamic>? _subscription;
  final _eventsController = StreamController<WsEvent>.broadcast();
  final _stateController = StreamController<WsConnectionState>.broadcast();

  bool _isConnected = false;
  bool _manualDisconnect = false;
  int _retryCount = 0;
  static const Duration _heartbeatInterval = Duration(seconds: 30);
  static const Duration _heartbeatTimeout = Duration(seconds: 15);

  Timer? _heartbeatTimer;
  Timer? _heartbeatTimeoutTimer;
  Timer? _reconnectTimer;
  String? _lastUrl;
  String? _lastUserId;

  @override
  Stream<WsEvent> get events => _eventsController.stream;

  @override
  Stream<WsConnectionState> get connectionState => _stateController.stream;

  @override
  bool get isConnected => _isConnected;

  @override
  String get wsBaseUrl => _wsBaseUrl;

  @override
  Future<void> connect(String url) async {
    final normalizedUrl = _normalizeWebSocketUrl(url);
    _lastUrl = normalizedUrl;
    _lastUserId = _extractUserId(normalizedUrl) ?? _lastUserId;
    _manualDisconnect = false;
    _updateConnectionState(WsConnectionState.connecting);

    try {
      await _subscription?.cancel();
      await _socket?.close();

      _socket = await WebSocket.connect(Uri.parse(normalizedUrl).toString());
      _isConnected = true;
      _retryCount = 0;
      _updateConnectionState(WsConnectionState.connected);
      _startHeartbeat();

      _subscription = _socket!.listen(
        (data) {
          try {
            final json = jsonDecode(data as String) as Map<String, dynamic>;
            if (_isHeartbeatPong(json)) {
              _heartbeatTimeoutTimer?.cancel();
              return;
            }
            _eventsController.add(_WsEventImpl.fromJson(json));
            _heartbeatTimeoutTimer?.cancel();
          } catch (e) {
            // Ignore parse errors
          }
        },
        onDone: () {
          _isConnected = false;
          _stopHeartbeat();
          _updateConnectionState(WsConnectionState.disconnected);
          if (!_manualDisconnect) {
            _scheduleReconnect();
          }
        },
        onError: (error) {
          _isConnected = false;
          _stopHeartbeat();
          _updateConnectionState(WsConnectionState.disconnected);
          if (!_manualDisconnect) {
            _scheduleReconnect();
          }
        },
      );
    } catch (e) {
      _isConnected = false;
      _stopHeartbeat();
      _updateConnectionState(WsConnectionState.disconnected);
      _scheduleReconnect();
    }
  }

  @override
  Future<void> disconnect() async {
    _manualDisconnect = true;
    _stopHeartbeat();
    _reconnectTimer?.cancel();
    await _subscription?.cancel();
    _subscription = null;
    await _socket?.close();
    _socket = null;
    _isConnected = false;
    _retryCount = 0;
    _updateConnectionState(WsConnectionState.disconnected);
  }

  @override
  Future<void> reconnect() async {
    await _subscription?.cancel();
    _subscription = null;
    await _socket?.close();
    _socket = null;
    _isConnected = false;
    _retryCount = 0;
    _manualDisconnect = false;
    await _reconnectWithFreshTicket();
  }

  @override
  void send(Map<String, dynamic> message) {
    if (_socket == null || !_isConnected) {
      AppLogger().warn('WebSocket send refused while disconnected');
      throw StateError('websocket_not_connected');
    }

    try {
      _socket!.add(jsonEncode(message));
    } catch (e, st) {
      AppLogger().error('Failed to send WebSocket message', e, st);
    }
  }

  void _startHeartbeat() {
    _heartbeatTimer?.cancel();
    _heartbeatTimer = Timer.periodic(_heartbeatInterval, (_) {
      send({'type': WsMessageType.heartbeat});
      _heartbeatTimeoutTimer?.cancel();
      _heartbeatTimeoutTimer = Timer(_heartbeatTimeout, () {
        _socket?.close();
      });
    });
  }

  void _stopHeartbeat() {
    _heartbeatTimer?.cancel();
    _heartbeatTimeoutTimer?.cancel();
  }

  void _updateConnectionState(WsConnectionState state) {
    _stateController.add(state);
  }

  void _scheduleReconnect() {
    if (_manualDisconnect) return;
    _updateConnectionState(WsConnectionState.reconnecting);

    final delay = reconnectDelay(_retryCount);
    _retryCount++;
    _reconnectTimer?.cancel();
    _reconnectTimer = Timer(delay, () {
      if (!_manualDisconnect) {
        _reconnectWithFreshTicket();
      }
    });
  }

  /// Exponential reconnect delay with bounded random jitter.
  ///
  /// Attempts are intentionally not capped: a client that was offline for
  /// hours must still recover without a process restart.
  static Duration reconnectDelay(int attempt, {double? jitterUnit}) {
    final exponent = attempt.clamp(0, 6);
    final baseSeconds = min(1 << exponent, 60);
    final normalizedJitter = (jitterUnit ?? Random.secure().nextDouble())
        .clamp(0.0, 1.0);
    return Duration(
      seconds: baseSeconds,
      milliseconds: (baseSeconds * 250 * normalizedJitter).round(),
    );
  }

  Future<void> _reconnectWithFreshTicket() async {
    final userId = _lastUserId;
    final ticketProvider = _ticketProvider;
    if (userId != null && userId.isNotEmpty && ticketProvider != null) {
      try {
        final ticket = await ticketProvider();
        if (ticket != null && ticket.isNotEmpty) {
          await connect(_buildUrl(userId, ticket));
          return;
        }
      } catch (e, st) {
        AppLogger().error('WS ticket refresh failed', e, st, 'ws');
      }
      _isConnected = false;
      _updateConnectionState(WsConnectionState.disconnected);
      _scheduleReconnect();
      return;
    }
    if (_lastUrl != null) {
      await connect(_lastUrl!);
    }
  }

  String _buildUrl(String userId, String ticket) {
    final base = wsBaseUrl.replaceFirst(RegExp(r'/+$'), '');
    return _normalizeWebSocketUrl(
      '$base/${Uri.encodeComponent(userId)}'
      '?${WsEndpoints.ticketParam}=${Uri.encodeQueryComponent(ticket)}',
    );
  }

  String? _extractUserId(String url) {
    final uri = Uri.tryParse(url);
    if (uri == null || uri.pathSegments.isEmpty) return null;
    return Uri.decodeComponent(uri.pathSegments.last);
  }

  bool _isHeartbeatPong(Map<String, dynamic> data) {
    final type = data['type']?.toString().toUpperCase();
    final content = data['content']?.toString().toUpperCase();
    return type == WsMessageType.heartbeat && content == 'PONG';
  }

  String _normalizeWebSocketUrl(String url) {
    final uri = Uri.parse(url);
    final resolved = uri.hasScheme ? uri : Uri.parse(_wsBaseUrl).resolve(url);
    final scheme = switch (resolved.scheme) {
      'http' => 'ws',
      'https' => 'wss',
      _ => resolved.scheme,
    };
    if (scheme != 'ws' && scheme != 'wss') {
      throw FormatException('unsupported WebSocket URL scheme', url);
    }
    return resolved.replace(scheme: scheme).toString();
  }

  @override
  void dispose() {
    _stopHeartbeat();
    _reconnectTimer?.cancel();
    _subscription?.cancel();
    _eventsController.close();
    _stateController.close();
    _socket?.close();
  }
}

/// Implementation of WsEvent.
class _WsEventImpl implements WsEvent {
  @override
  final String type;

  @override
  final Map<String, dynamic> data;

  @override
  final int timestamp;

  _WsEventImpl({
    required this.type,
    required this.data,
    required this.timestamp,
  });

  factory _WsEventImpl.fromJson(Map<String, dynamic> json) {
    return _WsEventImpl(
      type: json['type'] as String? ?? 'unknown',
      data: json['data'] as Map<String, dynamic>? ?? {},
      timestamp:
          json['timestamp'] as int? ?? DateTime.now().millisecondsSinceEpoch,
    );
  }
}
