"""只调用纯校验函数。核对金额、编号、引用及模型字段，不访问网络和真实语料。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/"services/api/app/knowledge"))
import answerer
import reranker


def checked(body,quote,index=1,**override):
    data={"answer":"合成回答","enough":True,"cited":[{"index":index,"quote":quote}]}
    return answerer.校验答案({**data,**override},{1:{"id":"a","文":body}})


def scored(body,quote,index=1):
    return reranker.校验打分([{"score":9,"index":index,"quote":quote}],{1:{"id":"a","text":body}})


class Evidence(unittest.TestCase):
    def test_number_and_text_shapes(self):
        for index in (True,1.0,"1",None,[1],{"n":1}):
            for fn,error in [(checked,answerer.生成失败),(scored,reranker.精排失败)]:
                with self.subTest(fn=fn.__name__,index=index), self.assertRaises(error):
                    fn("一段话","一段话",index)
        for quote in (42,["一段话"],False):
            for fn,error in [(checked,answerer.生成失败),(scored,reranker.精排失败)]:
                with self.subTest(fn=fn.__name__,quote=quote), self.assertRaises(error):
                    fn("一段话",quote)
        for invalid in ({"answer":12},{"missing":["无"]},{"cited":[{}]},{"cited":[1]}):
            with self.subTest(invalid=invalid),self.assertRaises(answerer.生成失败):
                checked("一段话","一段话",**invalid)
        with self.assertRaises(reranker.精排失败):
            reranker.校验打分([1],{1:{"id":"a","text":"合成报价"}})

    def test_amounts_and_operators(self):
        pairs=[
            ("工费为 148 元","48 元",False),("金额为 180 元","18",False),
            ("费率 1.25%","25%",False),("原价 >100 元","100 元",False),
            ("金额 3,800 元","800 元",False),("退补 -30 元","30 元",False),
            ("满 12 套可参与","** _ **",False),("不支持改址","支持改址",False),
            ("不可机洗","可机洗",False),("**工费为 48 元**","工费为48元",True),
            ("**≤3 星算差评**","≤3星算差评",True),("金额 3,800 元","3,800 元",True),
            ("单价 148 元，配件 48 元","48 元",True),("含 12.50 元辅料费","12.50 元",True),
            ("不支持改址","不支持改址",True),("原价 >100 元",">100 元",True)
        ]
        for body,quote,expected in pairs:
            with self.subTest(body=body,quote=quote):
                a=checked(body,quote)
                b=scored(body,quote)
                self.assertIs(a["引用们"][0]["原话可信"],expected)
                self.assertIs(b[0]["引文可信"],expected)


if __name__=="__main__":
    unittest.main()
