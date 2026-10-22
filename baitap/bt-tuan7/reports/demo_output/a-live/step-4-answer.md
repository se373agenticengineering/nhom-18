Dựa trên quy ước dự án (TypeScript, `session_cookie`), đây là middleware kiểm tra đăng nhập:

```typescript
import { Request, Response, NextFunction } from 'express';

export const authMiddleware = (req: Request, res: Response, next: NextFunction) => {
  const sessionId = req.cookies['session_id'];

  if (!sessionId) {
    return res.status(401).json({ error: 'Unauthorized' });
  }

  // Logic xác thực session tại đây
  next();
};
```

**Lưu ý:**
- Sử dụng `session_cookie` theo quy ước.
- Định dạng JSON trả về tuân thủ `snake_case` (ví dụ: `error` thay vì `errorMessage`).