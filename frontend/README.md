# PatentFlow frontend

Локальный запуск интеграции с API.

1. Запустите backend по инструкции в корневом README.
2. Создайте `frontend/.env.local` по `frontend/.env.example` и задайте тот же `CHIMRAR_API_TOKEN`, что у backend.
3. Из каталога `frontend` выполните `npm install` и `npm run dev`.

Vite передаёт запросы `/api` в backend и добавляет Bearer-токен из серверного окружения. После изменения окружения перезапустите Vite. Для собранного frontend нужен сервер, который обслуживает статику и проксирует `/api` с токеном. Dev-прокси работает через `npm run dev`.

Проект с именем PatentFlow создаётся при первой загрузке поддерживаемого файла. UUID сохраняется в localStorage текущего браузера. После перезагрузки список файлов восстанавливается из API. В нескольких вкладках первую загрузку выполняйте после создания проекта в одной вкладке.

Файлы отправляются по одному. Отклонённый файл можно выбрать повторно. Одинаковые байты возвращают существующую регистрацию. Сервер хранит версии оригиналов. Корзина для загруженных файлов недоступна, поскольку API удаления отсутствует.

Поддерживаются SDF, CSV, XLSX, DOCX, PDF и TXT. XLS преобразуйте в XLSX. Ограничения размера и содержимого проверяет backend, по умолчанию предел составляет 20 МиБ.

Кнопка «Начать анализ» запускает подготовку последних версий материалов. Интерфейс закрепляет ID файлов, проверяет оригиналы и вызывает автоматическую подготовку. Сервер запускает разбор и при однозначном плане — сопоставление. Статус обновляется каждые 1,5 секунды. Идентификатор текущего запуска сохраняется в localStorage, чтобы продолжить отслеживание после перезагрузки.

При потере связи доступна кнопка «Продолжить отслеживание». При запросе уточнений интерфейс показывает ожидание экспертной проверки. В разделе «Мои задачи» доступны вопросы распознавания и дела сопоставления. Эксперт указывает проверяющего, основание и при подтверждении связи — целевую запись и точную цитату. Ответ на вопрос создаёт новую версию подготовки и продолжает её отслеживание. На конфликт версии список обновляется для повторной проверки. Задачи без вариантов ответа требуют исправления исходных данных. После завершения сопоставления кнопка «К химическому анализу» открывает раздел «Формулы Маркуша». В нём доступны запуск химического анализа, выбор серии и каркаса, генерация вариантов и автоматическая проверка. Проверяющий может утвердить прошедший проверку вариант, отклонить его или запросить изменения. Текущий запуск сохраняется по проекту и запуску сопоставления. При потере связи нажмите «Обновить состояние». Для обработки очереди должен работать backend worker.

Разделы «Черновик заявки», «Редактор заявки» и «Притязания» используют серверные версии черновиков. Для генерации требуется актуальное утверждение формулы из текущего запуска Маркуша. Новые документы формируются на английском языке. Заголовок и ручные правки вводятся на английском. После перезагрузки отслеживание генерации продолжается. Для упавшей генерации доступно возобновление с сохранённых блоков.

Русские фрагменты исходных методик и других данных переводятся локальной моделью из `CHIMRAR_OLLAMA_MODEL`. Проверка сравнивает числа с оригиналами и отклоняет неполный перевод. Переводы сохраняются в контрольных точках задания с привязкой к исходному тексту и модели. Если модель отсутствует или перевод не проходит проверку, генерация завершается с сообщением об ошибке. После настройки модели перезапустите API и worker и повторно создайте черновик. Документ из полностью английских исходников формируется без модели. Перевод требует экспертной проверки. Предпросмотр и DOCX используют одно английское представление, оригиналы доступны отдельно в данных источников.

Для черновиков, созданных до этого изменения, создайте новую английскую версию из актуального утверждения формулы.

Редактор сохраняет отдельный разрешённый текстовый блок с выбранными ссылками на факты, идентификатором редактора, обоснованием и ожидаемой версией. Правка создаёт новую версию. При конфликте загружается актуальный документ, а введённый текст остаётся в поле до явного перехода к этой версии. Устаревший черновик доступен для просмотра. Притязания, структурные данные и изображения отображаются из серверного результата.

Проверки выполняются командами `npm run build` и `npm run lint`.

# React + TypeScript + Vite

This template provides a minimal setup to get React working in Vite with HMR and some ESLint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the ESLint configuration

If you are developing a production application, we recommend updating the configuration to enable type-aware lint rules:

```js
export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      // Other configs...

      // Remove tseslint.configs.recommended and replace with this
      tseslint.configs.recommendedTypeChecked,
      // Alternatively, use this for stricter rules
      tseslint.configs.strictTypeChecked,
      // Optionally, add this for stylistic rules
      tseslint.configs.stylisticTypeChecked,

      // Other configs...
    ],
    languageOptions: {
      parserOptions: {
        project: ['./tsconfig.node.json', './tsconfig.app.json'],
        tsconfigRootDir: import.meta.dirname,
      },
      // other options...
    },
  },
])

```

You can also install [eslint-plugin-react-x](https://npmx.dev/package/eslint-plugin-react-x) and [eslint-plugin-react-dom](https://npmx.dev/package/eslint-plugin-react-dom) for React-specific lint rules:

```js
// eslint.config.js
import reactX from 'eslint-plugin-react-x'
import reactDom from 'eslint-plugin-react-dom'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      // Other configs...
      // Enable lint rules for React
      reactX.configs['recommended-typescript'],
      // Enable lint rules for React DOM
      reactDom.configs.recommended,
    ],
    languageOptions: {
      parserOptions: {
        project: ['./tsconfig.node.json', './tsconfig.app.json'],
        tsconfigRootDir: import.meta.dirname,
      },
      // other options...
    },
  },
])

```
