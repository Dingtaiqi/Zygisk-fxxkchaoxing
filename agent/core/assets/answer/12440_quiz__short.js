(function() {
    var answers = __ANSWERSJSON__;
    var questionIndex = __CURRENTQUESTIONINDEX__;
    var isQuizMode = document.querySelector('form.answer-box') !== null;
    if (isQuizMode) {
        // 随堂练习简答题 - 直接修改Vue数据
        try {
            var quizList = vm.quizList;
            if (quizList && quizList.length > questionIndex) {
                quizList[questionIndex].personAnswer.content = answers[0] || '';
                // 找到当前题目的answer-item
                var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
                if (questionContainers.length > questionIndex) {
                    var questionContainer = questionContainers[questionIndex];
                    var textarea = questionContainer.querySelector('.quiz-short-answer textarea');
                    if (textarea) {
                        textarea.value = answers[0] || '';
                        textarea.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                }
                return '随堂简答题已填写: ' + (answers[0] || '') + ' (第' + (questionIndex + 1) + '题)';
            }
            return '随堂模式未找到简答题: quizList=' + (quizList ? '有' : '无') + ', index=' + questionIndex;
        } catch (e) {
            return '随堂简答题异常: ' + e.message;
        }
    } else {
        // 考试和作业模式 - 鲁棒性填充
        // 方法0: 检测写作题/无编辑器题型（editorItemNoEditor + textarea）
        var noEditorDiv = document.querySelector('div.editorItemNoEditor');
        if (noEditorDiv) {
            var ta = noEditorDiv.querySelector('textarea[id^="answer"]');
            if (ta) {
                ta.value = answers[0] || '';
                ta.dispatchEvent(new Event('input', { bubbles: true }));
                ta.dispatchEvent(new Event('change', { bubbles: true }));
                // 调用页面字数统计/写入隐藏域
                var qid = ta.getAttribute('dataid') || ta.id.replace('answer', '');
                try { inputEnglishWriting(ta, qid); } catch(e) {}
                return '写作题已填写: ' + (answers[0] || '').substring(0, 30) + '...';
            }
        }
        var filled = 0;
        // 通用刷新函数：强制刷新文本框内容并触发所有必要事件
        var refreshEditor = function(ue, answer) {
            if (!ue || !ue.ueditor) return false;
            try {
                var ueditor = ue.ueditor;
                var content = answer || '';
                // 1. 直接设置 UEditor 内容
                ueditor.setContent(content);
                ueditor.adjustHeight();
                // 2. 找到编辑器内部的 contenteditable div 并直接设置内容
                var editorDiv = ueditor.editor || ueditor.body;
                if (editorDiv) {
                    editorDiv.innerHTML = content;
                    editorDiv.focus();
                    editorDiv.dispatchEvent(new Event('input', { bubbles: true }));
                    editorDiv.dispatchEvent(new Event('change', { bubbles: true }));
                    editorDiv.dispatchEvent(new Event('blur', { bubbles: true }));
                    editorDiv.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true }));
                }
                // 3. 触发 UEditor 内部的内容变更事件
                if (ueditor.fireContentChange) {
                    ueditor.fireContentChange();
                }
                // 4. 清除占位符
                if (ueditor.clearPlaceHolder) {
                    ueditor.clearPlaceHolder('请输入答案');
                }
                // 5. 隐藏所有可能的占位符元素
                var hidePlaceHolder = function(container) {
                    if (!container) return;
                    container.querySelectorAll('.placeholder, [placeholder*="请输入答案"], [data-placeholder*="请输入答案"]').forEach(function(el) {
                        el.style.display = 'none';
                    });
                    var allElements = container.querySelectorAll('*');
                    allElements.forEach(function(el) {
                        if (el.children.length === 0 && el.textContent === '请输入答案') {
                            el.style.display = 'none';
                        }
                    });
                };
                hidePlaceHolder(editorDiv);
                hidePlaceHolder(ueditor.body);
                hidePlaceHolder(document.body);
                return true;
            } catch (e) {
                return false;
            }
        };
        // 方法1: 通过 window.editors (UEditor)
        if (window.editors && window.editors.length > 0) {
            for (var i = 0; i < window.editors.length; i++) {
                if (refreshEditor(window.editors[i], answers[0])) {
                    filled++;
                    break;
                }
            }
        }
        // 方法1.5: 通过全局 editor 变量（作业页面）
        if (filled === 0 && window.editor) {
            if (refreshEditor(window.editor, answers[0])) {
                filled++;
            }
        }
        // 方法2: 通过 textarea 或 input 元素
        if (filled === 0) {
            // 查找所有可能的简答输入框
            var selectors = [
                'textarea[name^="answer"]',
                'input[name^="answer"]',
                '#answerEditor',
                'textarea[name^="my-content"]',
                'textarea[name^="content"]',
                'textarea',
                'div[contenteditable="true"]',
                '.ueditor-container',
                '.editorItem'
            ];
            var found = null;
            for (var s = 0; s < selectors.length && !found; s++) {
                var elements = document.querySelectorAll(selectors[s]);
                for (var j = 0; j < elements.length; j++) {
                    var el = elements[j];
                    if (el.tagName === 'TEXTAREA' || el.tagName === 'INPUT') {
                        found = el;
                        break;
                    } else if (el.contentEditable === 'true') {
                        found = el;
                        break;
                    } else if (el.classList.contains('ueditor-container') || el.classList.contains('editorItem')) {
                        // 可能是富文本编辑器容器，尝试查找内部的 textarea 或 contenteditable
                        var inner = el.querySelector('textarea, div[contenteditable="true"]');
                        if (inner) {
                            found = inner;
                            break;
                        }
                    }
                }
            }
            if (found) {
                if (found.tagName === 'TEXTAREA' || found.tagName === 'INPUT') {
                    found.value = answers[0] || '';
                    found.dispatchEvent(new Event('input', { bubbles: true }));
                    found.dispatchEvent(new Event('change', { bubbles: true }));
                } else {
                    found.textContent = answers[0] || '';
                    found.dispatchEvent(new Event('input', { bubbles: true }));
                    found.dispatchEvent(new Event('change', { bubbles: true }));
                }
                filled++;
            }
        }
        // 方法3: 通用选择器作为最后的手段
        if (filled === 0) {
            var generic = document.querySelector('textarea, input[type="text"]');
            if (generic) {
                generic.value = answers[0] || '';
                generic.dispatchEvent(new Event('input', { bubbles: true }));
                generic.dispatchEvent(new Event('change', { bubbles: true }));
                filled++;
            }
        }
        return '考试简答题已填写: ' + (answers[0] || '') + ' (填了' + filled + '个)';
    }
})();