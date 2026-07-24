class DesktopEndpointConfig {
  const DesktopEndpointConfig({
    required this.environment,
    required this.apiBaseUrl,
    required this.wsBaseUrl,
    required this.endpointId,
    required this.releaseBuild,
  });

  final String environment;
  final String apiBaseUrl;
  final String wsBaseUrl;
  final String endpointId;
  final bool releaseBuild;

  String? validate() {
    if (releaseBuild && environment != 'sit' && environment != 'prod') {
      return 'Release 构建必须使用 sit 或 prod 环境。';
    }
    final apiError = _validateUrl(
      'API_BASE_URL',
      apiBaseUrl,
      secureScheme: 'https',
      developmentScheme: 'http',
    );
    if (apiError != null) return apiError;
    final wsError = _validateUrl(
      'WS_BASE_URL',
      wsBaseUrl,
      secureScheme: 'wss',
      developmentScheme: 'ws',
    );
    if (wsError != null) return wsError;
    if (!RegExp(r'^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$')
        .hasMatch(endpointId)) {
      return 'ENDPOINT_ID 缺失或格式无效。';
    }
    return null;
  }

  String? _validateUrl(
    String name,
    String value, {
    required String secureScheme,
    required String developmentScheme,
  }) {
    final uri = Uri.tryParse(value);
    if (value.isEmpty || uri == null || !uri.hasAuthority || uri.host.isEmpty) {
      return '$name 必须是显式的绝对地址。';
    }
    final allowedSchemes = releaseBuild
        ? <String>{secureScheme}
        : <String>{secureScheme, developmentScheme};
    if (!allowedSchemes.contains(uri.scheme.toLowerCase())) {
      return releaseBuild
          ? '$name 必须使用 ${secureScheme.toUpperCase()}。'
          : '$name 使用了不支持的协议。';
    }
    if (uri.userInfo.isNotEmpty || uri.hasQuery || uri.hasFragment) {
      return '$name 不得包含凭据、查询参数或片段。';
    }
    final host = uri.host.toLowerCase().replaceFirst(RegExp(r'\.$'), '');
    if (releaseBuild && _isUnsafeReleaseHost(host)) {
      return '$name 不得使用本机、回环或保留测试域名。';
    }
    return null;
  }

  bool _isUnsafeReleaseHost(String host) {
    if (host == 'localhost' ||
        host == 'localhost.localdomain' ||
        host == '0.0.0.0' ||
        host == '::' ||
        host == '::1' ||
        host.startsWith('127.')) {
      return true;
    }
    return host == 'example.com' ||
        host == 'example.net' ||
        host == 'example.org' ||
        host.endsWith('.example') ||
        host.endsWith('.example.com') ||
        host.endsWith('.example.net') ||
        host.endsWith('.example.org') ||
        host.endsWith('.invalid') ||
        host.endsWith('.test');
  }
}
