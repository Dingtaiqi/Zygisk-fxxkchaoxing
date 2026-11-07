(function() {
    var answers = __ANSWERSJSON__;
    var questionIndex = __CURRENTQUESTIONINDEX__;
    var findChapterTestContainers = function() {
        var ct = document.querySelectorAll('div.Py-mian1.singleQuesId');
        if (ct.length > 0) return ct;
        var iframes = document.querySelectorAll('iframe');
        for (var i = 0; i < iframes.length; i++) {
            try {
                var doc = iframes[i].contentDocument || iframes[i].contentWindow.document;
                if (!doc) continue;
                ct = doc.querySelectorAll('div.Py-mian1.singleQuesId');
                if (ct.length > 0) return ct;
                var innerIframes = doc.querySelectorAll('iframe');
                for (var j = 0; j < innerIframes.length; j++) {
                    try {
                        var innerDoc = innerIframes[j].contentDocument || innerIframes[j].contentWindow.document;
                        if (!innerDoc) continue;
                        ct = innerDoc.querySelectorAll('div.Py-mian1.singleQuesId');
                        if (ct.length > 0) return ct;
                    } catch(e3) {}
                }
            } catch(e2) {}
        }
        return null;
    };
    var ctAll = findChapterTestContainers();
    var isChapterTest = ctAll !== null;
    var isQuizMode = document.querySelector('form.answer-box, .quiz-input, .answer-item, .quiz-short-answer') !== null;
    if (isChapterTest) {
        var ctContainers = findChapterTestContainers();
        if (ctContainers && ctContainers.length > questionIndex) {
            var container = ctContainers[questionIndex];
            var editors = container.querySelectorAll('.ananas-editor-answer');
            var textareas = container.querySelectorAll('textarea[name^="answer"]');
            for (var i = 0; i < answers.length && i < editors.length; i++) {
                editors[i].innerHTML = '<p>' + answers[i] + '</p>';
            }
            for (var i = 0; i < answers.length && i < textareas.length; i++) {
                textareas[i].value = answers[i];
                textareas[i].dispatchEvent(new Event('input', {bubbles:true}));
            }
            if (window.editors) {
                for (var i = 0; i < answers.length && i < window.editors.length; i++) {
                    try {
                        window.editors[i].ueditor.setContent(answers[i]);
                    } catch(e) {}
                }
            }
            return '章节测验填空已填' + answers.length + '空';
        }
        return '章节测验未找到填空';
    } else if (isQuizMode) {
        // 随堂练习填空题 - 直接修改Vue数据
        try {
            var quizList = vm.quizList;
            if (quizList && quizList.length > questionIndex) {
                var blankAnswer = quizList[questionIndex].personAnswer.blankAnswer;
                for (var i = 0; i < answers.length && i < blankAnswer.length; i++) {
                    blankAnswer[i].content = answers[i];
                }
                // 找到当前题目的answer-item
                var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
                if (questionContainers.length > questionIndex) {
                    var questionContainer = questionContainers[questionIndex];
                    var textareas = questionContainer.querySelectorAll('.quiz-input textarea');
                    textareas.forEach(function(ta, idx) {
                        if (answers[idx]) {
                            ta.value = answers[idx];
                            ta.dispatchEvent(new Event('input', { bubbles: true }));
                        }
                    });
                }
                return '随堂填空题已填写: ' + answers.join(', ') + ' (第' + (questionIndex + 1) + '题)';
            }
            return '随堂模式未找到填空题: quizList=' + (quizList ? '有' : '无') + ', index=' + questionIndex;
        } catch (e) {
            // Vue数据不可用，尝试直接通过DOM填充
            var questionContainers = document.querySelectorAll('form.answer-box > .answer-item');
            if (questionContainers.length > questionIndex) {
                var questionContainer = questionContainers[questionIndex];
                var textareas = questionContainer.querySelectorAll('.quiz-input textarea, textarea');
                textareas.forEach(function(ta, idx) {
                    if (answers[idx]) {
                        ta.value = answers[idx];
                        ta.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                });
                return '随堂填空题已填写（DOM回退）: ' + answers.join(', ') + ' (第' + (questionIndex + 1) + '题)';
            }
            return '随堂填空题异常: ' + e.message;
        }
    } else {
        // 考试和作业模式 - 鲁棒性填充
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
                    // 先清空
                    editorDiv.innerHTML = content;
                    // 聚焦
                    editorDiv.focus();
                    // 触发多个事件确保框架检测到变化
                    editorDiv.dispatchEvent(new Event('input', { bubbles: true }));
                    editorDiv.dispatchEvent(new Event('change', { bubbles: true }));
                    editorDiv.dispatchEvent(new Event('blur', { bubbles: true }));
                    // 触发 keyup 事件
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
            for (var i = 0; i < answers.length && i < window.editors.length; i++) {
                if (refreshEditor(window.editors[i], answers[i])) {
                    filled++;
                }
            }
        }
        // 方法1.5: 通过全局 editor 变量（作业页面）
        if (filled < answers.length && window.editor) {
            if (refreshEditor(window.editor, answers[filled])) {
                filled++;
            }
        }
        // 方法2: 通过 textarea 或 input 元素
        if (filled < answers.length) {
            // 查找所有可能的填空输入框
            var selectors = [
                'textarea[name^="answer"]',
                'input[name^="answer"]',
                'textarea[name^="blank"]',
                'input[name^="blank"]',
                'textarea[name^="my-content"]',
                'input[type="text"]',
                '.editorItem textarea',
                '.ueditor-container textarea',
                'div[contenteditable="true"]'
            ];
            var allInputs = [];
            for (var s = 0; s < selectors.length; s++) {
                var inputs = document.querySelectorAll(selectors[s]);
                for (var j = 0; j < inputs.length; j++) {
                    allInputs.push(inputs[j]);
                }
            }
            // 去重
            allInputs = Array.from(new Set(allInputs));
            // 按顺序填充
            for (var i = 0; i < answers.length && i < allInputs.length; i++) {
                var input = allInputs[i];
                if (input.tagName === 'TEXTAREA' || input.tagName === 'INPUT') {
                    input.value = answers[i] || '';
                    input.dispatchEvent(new Event('input', { bubbles: true }));
                    filled++;
                } else if (input.contentEditable === 'true') {
                    input.textContent = answers[i] || '';
                    input.dispatchEvent(new Event('input', { bubbles: true }));
                    filled++;
                }
            }
        }
        // 方法3: 如果只有一个空，尝试通用选择器
        if (filled === 0 && answers.length === 1) {
            var generic = document.querySelector('textarea, input[type="text"]');
            if (generic) {
                generic.value = answers[0] || '';
                generic.dispatchEvent(new Event('input', { bubbles: true }));
                filled++;
            }
        }
        return '考试填空题已填写: ' + answers.join(', ') + ' (填了' + filled + '个空)';
    }
})();