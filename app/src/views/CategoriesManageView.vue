<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { showConfirmDialog, showToast } from 'vant'

import { createCategoryApi, updateCategoryApi } from '@/api/analytics'
import { fetchCategoriesApi, type CategoryItem, type CategoryType } from '@/api/bookkeeping'
import { useBookkeepingStore } from '@/stores/bookkeeping'
import { resolveCategoryIcon } from '@/utils/icons'

const router = useRouter()
const store = useBookkeepingStore()

const allCategories = ref<CategoryItem[]>([])
const activeType = ref<CategoryType>('expense')
const showForm = ref(false)
const editingId = ref<number | null>(null)
const formName = ref('')
const formIcon = ref('food')
const saving = ref(false)

const iconOptions = [
  'food',
  'coffee',
  'snack',
  'transport',
  'express',
  'shopping',
  'daily',
  'housing',
  'entertainment',
  'medical',
  'telecom',
  'education',
  'cloud',
  'digital',
  'pet',
  'social',
  'beauty',
  'sport',
  'travel',
  'subscription',
  'other-expense',
  'salary',
  'bonus',
  'investment',
  'transfer',
  'other-income',
]

const filteredCategories = computed(() =>
  allCategories.value.filter((c) => c.type === activeType.value),
)

async function loadList(): Promise<void> {
  allCategories.value = await fetchCategoriesApi(undefined, true)
}

function openCreate(): void {
  editingId.value = null
  formName.value = ''
  formIcon.value = activeType.value === 'expense' ? 'food' : 'salary'
  showForm.value = true
}

function openEdit(cat: CategoryItem): void {
  if (cat.is_preset) {
    showToast('系统预设分类不支持修改')
    return
  }
  editingId.value = cat.id
  formName.value = cat.name
  formIcon.value = cat.icon
  showForm.value = true
}

async function handleSave(): Promise<void> {
  const name = formName.value.trim()
  if (!name) {
    showToast('请输入分类名称')
    return
  }
  saving.value = true
  try {
    if (editingId.value === null) {
      await createCategoryApi({
        type: activeType.value,
        name,
        icon: formIcon.value,
        sort_order: filteredCategories.value.length + 1,
      })
      showToast('已新增分类')
    } else {
      await updateCategoryApi(editingId.value, {
        name,
        icon: formIcon.value,
      })
      showToast('已更新分类')
    }
    showForm.value = false
    await Promise.all([loadList(), store.loadCategories()])
  } catch {
    showToast('保存失败')
  } finally {
    saving.value = false
  }
}

async function handleToggleArchive(cat: CategoryItem): Promise<void> {
  if (!cat.is_archived) {
    try {
      await showConfirmDialog({
        title: '确认归档',
        message: `归档「${cat.name}」后，记账页将不再显示该分类（历史流水不受影响），确定继续？`,
      })
    } catch {
      return
    }
  }
  try {
    await updateCategoryApi(cat.id, { is_archived: !cat.is_archived })
    showToast(cat.is_archived ? '已恢复分类' : '已归档分类')
    await Promise.all([loadList(), store.loadCategories()])
  } catch {
    showToast('操作失败')
  }
}

onMounted(() => {
  void loadList()
})
</script>

<template>
  <div class="manage-page">
    <van-nav-bar title="分类管理" left-arrow right-text="新增" @click-left="router.back()" @click-right="openCreate" />

    <van-tabs v-model:active="activeType">
      <van-tab title="支出分类" name="expense" />
      <van-tab title="收入分类" name="income" />
    </van-tabs>

    <van-cell-group inset style="margin-top: 12px">
      <van-cell
        v-for="cat in filteredCategories"
        :key="cat.id"
        :title="cat.name"
        :label="cat.is_archived ? '已归档' : undefined"
        clickable
        @click="openEdit(cat)"
      >
        <template #icon>
          <van-icon
            :name="resolveCategoryIcon(cat.icon, cat.name).icon"
            :color="resolveCategoryIcon(cat.icon, cat.name).color"
            size="20"
            style="margin-right: 10px"
          />
        </template>
        <template #right-icon>
          <van-tag v-if="cat.is_preset" type="default">系统预设</van-tag>
          <van-button
            v-else
            size="mini"
            plain
            :type="cat.is_archived ? 'primary' : 'warning'"
            @click.stop="handleToggleArchive(cat)"
          >
            {{ cat.is_archived ? '恢复' : '归档' }}
          </van-button>
        </template>
      </van-cell>
    </van-cell-group>

    <van-popup v-model:show="showForm" position="bottom" round>
      <div class="form-sheet">
        <div class="form-title">{{ editingId === null ? '新增自定义分类' : '编辑分类' }}</div>
        <van-cell-group inset>
          <van-field v-model="formName" label="名称" placeholder="如：宠物 / 咖啡" />
          <van-field label="图标">
            <template #input>
              <div class="icon-grid">
                <button
                  v-for="iconKey in iconOptions"
                  :key="iconKey"
                  type="button"
                  class="icon-btn"
                  :class="{ 'icon-btn--active': formIcon === iconKey }"
                  @click="formIcon = iconKey"
                >
                  <van-icon
                    :name="resolveCategoryIcon(iconKey).icon"
                    :color="resolveCategoryIcon(iconKey).color"
                    size="20"
                  />
                </button>
              </div>
            </template>
          </van-field>
        </van-cell-group>
        <div style="padding: 16px">
          <van-button type="primary" block round :loading="saving" @click="handleSave">
            保存
          </van-button>
        </div>
      </div>
    </van-popup>
  </div>
</template>

<style scoped>
.manage-page {
  min-height: 100vh;
  background: #f7f8fa;
  padding-bottom: 24px;
}

.form-sheet {
  padding: 16px 0 20px;
}

.form-title {
  text-align: center;
  font-size: 16px;
  font-weight: 600;
  margin-bottom: 12px;
}

.icon-grid {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 8px;
}

.icon-btn {
  width: 34px;
  height: 34px;
  border-radius: 50%;
  border: 1px solid #ebedf0;
  background: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
}

.icon-btn--active {
  border-color: #1677ff;
  background: #e8f3ff;
}
</style>
