Dựa trên quy ước dự án (REST, `/v1`, `snake_case`, `TypeScript`, `PostgreSQL`), đây là thiết kế cho endpoint lấy danh sách user:

### 1. Schema bảng (PostgreSQL)
```sql
CREATE TABLE users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(50) NOT NULL,
    email VARCHAR(255) UNIQUE NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
```

### 2. Endpoint Definition
*   **Method:** `GET`
*   **Path:** `/v1/users`
*   **Response (JSON):**
```json
{
  "data": [
    {
      "id": 1,
      "username": "example_user",
      "email": "user@example.com",
      "created_at": "2023-10-27T10:00:00Z"
    }
  ],
  "meta": {
    "total": 1
  }
}
```

### 3. TypeScript Implementation (Controller snippet)
```typescript
// GET /v1/users
export const getUsers = async (req: Request, res: Response) => {
  const users = await db.query('SELECT id, username, email, created_at FROM users');
  res.status(200).json({ data: users.rows });
};
```