import api from "./api";

// Admin-only user management. The user list never carries a password; the
// admin's 👁 asks for one user's password on its own (viewPassword, audited).
export const adminService = {
  modules: () => api.get("/admin/modules"),
  users: () => api.get("/admin/users"),
  createUser: (payload) => api.post("/admin/users", payload),
  updateUser: (id, payload) => api.put(`/admin/users/${id}`, payload),
  resetPassword: (id, password) => api.post(`/admin/users/${id}/reset-password`, { password }),
  // The admin's 👁 (30 Nov 2026): the password from its sealed copy; each look is audited.
  viewPassword: (id) => api.get(`/admin/users/${id}/password`),
  deleteUser: (id) => api.delete(`/admin/users/${id}`),
};
