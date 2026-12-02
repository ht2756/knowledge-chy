<template>
  <div class="login-page">
    <div class="login-card section-card">
      <div class="login-header">
        <div class="login-badge">
          <el-icon :size="24"><OfficeBuilding /></el-icon>
        </div>
        <h1>房屋安全知识库</h1>
        <p class="muted-text">辅助分析与证据溯源工作台</p>
      </div>

      <el-alert
        v-if="errorMsg"
        type="error"
        :title="errorMsg"
        show-icon
        :closable="false"
        style="margin-bottom: 16px"
      />

      <el-form
        ref="formRef"
        :model="form"
        :rules="rules"
        label-position="top"
        @submit.prevent="handleSubmit"
      >
        <el-form-item label="账号" prop="username">
          <el-input
            v-model="form.username"
            placeholder="请输入机构试点账号"
            autocomplete="username"
            size="large"
            data-testid="login-username"
          />
        </el-form-item>

        <el-form-item label="密码" prop="password">
          <el-input
            v-model="form.password"
            type="password"
            show-password
            placeholder="请输入登录密码"
            autocomplete="current-password"
            size="large"
            data-testid="login-password"
            @keyup.enter="handleSubmit"
          />
        </el-form-item>

        <el-button
          type="primary"
          size="large"
          :loading="submitting"
          class="submit-btn"
          native-type="submit"
          data-testid="login-submit"
        >
          登录工作台
        </el-button>
      </el-form>

      <div class="login-footer muted-text">
        辅助分析，未经专业鉴定，需现场复核 · 所有档案按机构权限隔离与脱敏展示
      </div>
    </div>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { OfficeBuilding } from '@element-plus/icons-vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const authStore = useAuthStore()

const formRef = ref(null)
const submitting = ref(false)
const errorMsg = ref('')

const form = reactive({
  username: '',
  password: ''
})

const rules = {
  username: [{ required: true, message: '请输入账号', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

async function handleSubmit() {
  if (!formRef.value) return
  try {
    await formRef.value.validate()
  } catch {
    return
  }

  submitting.value = true
  errorMsg.value = ''
  try {
    await authStore.login(form.username.trim(), form.password)
    ElMessage.success('登录成功')
    const redirect = typeof route.query.redirect === 'string' ? route.query.redirect : '/buildings'
    await router.push(redirect || '/buildings')
  } catch (err) {
    errorMsg.value = err?.message || '账号或密码错误，请重试'
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.login-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: linear-gradient(135deg, #f0f4f8 0%, #e2e8f0 100%);
}

.login-card {
  width: 100%;
  max-width: 420px;
  padding: 32px 28px 24px;
}

.login-header {
  text-align: center;
  margin-bottom: 24px;
}

.login-badge {
  width: 48px;
  height: 48px;
  margin: 0 auto 12px;
  border-radius: 12px;
  background: var(--brand-light);
  color: var(--brand-primary);
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-header h1 {
  margin: 0 0 6px;
  font-size: 22px;
  font-weight: 700;
}

.submit-btn {
  width: 100%;
  margin-top: 8px;
}

.login-footer {
  margin-top: 20px;
  padding-top: 14px;
  border-top: 1px solid var(--border-color);
  text-align: center;
  font-size: 12px;
  line-height: 1.5;
}
</style>
