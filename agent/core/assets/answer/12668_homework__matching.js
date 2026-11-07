(function() {
    var answers = __SORTANSWERSJSON__;
    var items = document.querySelectorAll('div.sortQuestion div.item');
    if (items.length === 0) items = document.querySelectorAll('div.matchingBox div.sortQuestion div.item');
    var filled = 0;
    for (var i = 0; i < answers.length && i < items.length; i++) {
        var targetClass = 'op' + answers[i];
        var lis = items[i].querySelectorAll('li');
        for (var j = 0; j < lis.length; j++) {
            if (lis[j].classList.contains(targetClass)) {
                var li = lis[j];
                // 清理同组旧选中态 + 设置选中
                for (var k = 0; k < lis.length; k++) { lis[k].classList.remove('on'); }
                li.classList.add('on');
                // 直接设置hidden input（nextElementSibling就是对应的input）
                var input = items[i].nextElementSibling;
                if (input && input.name === 'answerSelect') {
                    input.value = answers[i];
                }
                // 直接调用页面保存函数
                if (typeof sortQuestionSetAnswer === 'function') sortQuestionSetAnswer($(li));
                if (typeof fireAnswerChangeEvent === 'function') fireAnswerChangeEvent(li);
                filled++;
                break;
            }
        }
    }
    return '排序题已填写 ' + filled + '/' + answers.length + ' 个位置';
})();