import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:im_ui/im_ui.dart';
import 'auth_providers.dart';

class LoginPage extends ConsumerStatefulWidget {
  const LoginPage({super.key});

  @override
  ConsumerState<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends ConsumerState<LoginPage> {
  final _usernameController = TextEditingController();
  final _passwordController = TextEditingController();
  bool _isLoading = false;
  bool _obscurePassword = true;

  @override
  void dispose() {
    _usernameController.dispose();
    _passwordController.dispose();
    super.dispose();
  }

  Future<void> _login() async {
    if (_usernameController.text.isEmpty || _passwordController.text.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('请输入用户名和密码')),
      );
      return;
    }

    setState(() => _isLoading = true);

    try {
      await ref.read(authStateProvider.notifier).login(
            _usernameController.text,
            _passwordController.text,
          );

      if (mounted) {
        final authState = ref.read(authStateProvider);
        if (authState.isAuthenticated) {
          context.go('/chat');
        } else {
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(content: Text(authState.error ?? '登录失败')),
          );
        }
      }
    } finally {
      if (mounted) {
        setState(() => _isLoading = false);
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: ImTokens.wechatPageBg,
      body: Center(
        child: Container(
          width: 380,
          padding: const EdgeInsets.symmetric(horizontal: 40, vertical: 48),
          decoration: BoxDecoration(
            color: Colors.white,
            borderRadius: BorderRadius.circular(8),
            boxShadow: [
              BoxShadow(
                color: Colors.black.withValues(alpha: 0.08),
                blurRadius: 24,
                offset: const Offset(0, 4),
              ),
            ],
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Container(
                width: 64,
                height: 64,
                decoration: BoxDecoration(
                  color: ImTokens.wechatGreen,
                  borderRadius: BorderRadius.circular(12),
                ),
                child: const Icon(
                  Icons.chat,
                  color: Colors.white,
                  size: 36,
                ),
              ),
              const SizedBox(height: 16),
              const Text(
                'IM',
                style: TextStyle(
                  fontSize: 22,
                  fontWeight: FontWeight.w600,
                  color: ImTokens.wechatTextPrimary,
                ),
              ),
              const SizedBox(height: 8),
              Text(
                '登录以继续',
                style: TextStyle(
                  fontSize: 14,
                  color: ImTokens.wechatTextSecondary,
                ),
              ),
              const SizedBox(height: 32),
              Semantics(
                identifier: 'im.login.username',
                child: TextField(
                  controller: _usernameController,
                style: const TextStyle(fontSize: 15),
                decoration: InputDecoration(
                  hintText: '用户名',
                  hintStyle: TextStyle(
                    color: ImTokens.wechatTextTertiary,
                    fontSize: 15,
                  ),
                  filled: true,
                  fillColor: ImTokens.wechatInputBg,
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(6),
                    borderSide: BorderSide.none,
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(6),
                    borderSide: const BorderSide(
                      color: ImTokens.wechatGreen,
                      width: 1.5,
                    ),
                  ),
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 14,
                    vertical: 14,
                  ),
                  prefixIcon: Icon(
                    Icons.person_outline,
                    color: ImTokens.wechatTextSecondary,
                    size: 20,
                  ),
                ),
                  onSubmitted: (_) => _login(),
                ),
              ),
              const SizedBox(height: 12),
              Semantics(
                identifier: 'im.login.password',
                child: TextField(
                  controller: _passwordController,
                obscureText: _obscurePassword,
                style: const TextStyle(fontSize: 15),
                decoration: InputDecoration(
                  hintText: '密码',
                  hintStyle: TextStyle(
                    color: ImTokens.wechatTextTertiary,
                    fontSize: 15,
                  ),
                  filled: true,
                  fillColor: ImTokens.wechatInputBg,
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(6),
                    borderSide: BorderSide.none,
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(6),
                    borderSide: const BorderSide(
                      color: ImTokens.wechatGreen,
                      width: 1.5,
                    ),
                  ),
                  contentPadding: const EdgeInsets.symmetric(
                    horizontal: 14,
                    vertical: 14,
                  ),
                  prefixIcon: Icon(
                    Icons.lock_outline,
                    color: ImTokens.wechatTextSecondary,
                    size: 20,
                  ),
                  suffixIcon: IconButton(
                    icon: Icon(
                      _obscurePassword
                          ? Icons.visibility_off_outlined
                          : Icons.visibility_outlined,
                      color: ImTokens.wechatTextSecondary,
                      size: 20,
                    ),
                    onPressed: () {
                      setState(
                          () => _obscurePassword = !_obscurePassword);
                    },
                  ),
                ),
                  onSubmitted: (_) => _login(),
                ),
              ),
              const SizedBox(height: 24),
              SizedBox(
                width: double.infinity,
                height: 44,
                child: Semantics(
                  identifier: 'im.login.submit',
                  child: ElevatedButton(
                    onPressed: _isLoading ? null : _login,
                  style: ElevatedButton.styleFrom(
                    backgroundColor: ImTokens.wechatGreen,
                    disabledBackgroundColor:
                        ImTokens.wechatGreen.withValues(alpha: 0.5),
                    foregroundColor: Colors.white,
                    elevation: 0,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(6),
                    ),
                  ),
                  child: _isLoading
                      ? const SizedBox(
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            color: Colors.white,
                          ),
                        )
                      : const Text(
                          '登录',
                          style: TextStyle(
                            fontSize: 15,
                            fontWeight: FontWeight.w600,
                          ),
                          ),
                  ),
                ),
              ),
              const SizedBox(height: 20),
              Row(
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  Text(
                    '没有账号？',
                    style: TextStyle(
                      color: ImTokens.wechatTextSecondary,
                      fontSize: 13,
                    ),
                  ),
                  Semantics(
                    identifier: 'im.login.open-register',
                    link: true,
                    child: GestureDetector(
                      onTap: () => context.go('/register'),
                    child: const Text(
                      '立即注册',
                      style: TextStyle(
                        color: ImTokens.wechatGreen,
                        fontSize: 13,
                        fontWeight: FontWeight.w500,
                      ),
                      ),
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }
}
